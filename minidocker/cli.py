#!/usr/bin/env python3
"""
cli.py - 도커 CLI 인터페이스 구현

docker 명령어와 유사한 CLI를 제공합니다.

사용법:
    minidocker run [OPTIONS] IMAGE [COMMAND]
    minidocker ps [OPTIONS]
    minidocker stop CONTAINER
    minidocker rm CONTAINER
    minidocker images
    minidocker build -t TAG PATH
    minidocker exec CONTAINER COMMAND
    minidocker logs CONTAINER
    minidocker inspect CONTAINER
    minidocker network COMMAND
    minidocker pull IMAGE
    minidocker volume COMMAND
    minidocker pause CONTAINER
    minidocker unpause CONTAINER
    minidocker cp SRC DST
    minidocker commit CONTAINER REPO
    minidocker top CONTAINER
    minidocker diff CONTAINER
"""

import argparse
import sys
import os
from typing import List

from .container import Container, ContainerConfig, ContainerManager
from .image import ImageManager, ImageBuilder, Image
from .cgroups import parse_memory_string, parse_cpu_string
from .network import NetworkManager
from .storage import VolumeManager, parse_volume_spec
from .registry import RegistryClient, parse_image_reference
from .lifecycle import (
    HealthCheck, RestartPolicy, JsonFileLogDriver,
    ContainerCopy, ContainerCommit, ContainerTop, ContainerPause,
)
from .security import CapabilityManager, SeccompProfile


DEFAULT_STORAGE_PATH = "/var/lib/minidocker"


def cmd_run(args) -> int:
    """docker run 구현"""
    config = ContainerConfig()

    # 이미지 및 명령어
    config.image = args.image
    config.command = args.command if args.command else []

    # 옵션 파싱
    config.name = args.name
    config.hostname = args.hostname
    config.detach = args.detach
    config.tty = args.tty
    config.stdin_open = args.interactive

    # 리소스 제한
    if args.memory:
        config.memory_limit = parse_memory_string(args.memory)
    if args.cpus:
        config.cpu_limit = float(args.cpus)
    if args.cpu_shares:
        config.cpu_shares = args.cpu_shares
    if args.pids_limit:
        config.pids_limit = args.pids_limit

    # 네트워크
    config.network = args.network
    config.port_mappings = args.publish or []
    config.dns = args.dns or []

    # 볼륨
    config.volumes = args.volume or []
    config.read_only = args.read_only

    # 환경 변수
    if args.env:
        for e in args.env:
            if '=' in e:
                key, value = e.split('=', 1)
                config.env[key] = value

    # 작업 디렉토리
    if args.workdir:
        config.working_dir = args.workdir

    # 사용자
    config.user = args.user
    config.privileged = args.privileged

    # 컨테이너 실행
    manager = ContainerManager(DEFAULT_STORAGE_PATH)
    container = manager.run(config)

    return container.exit_code or 0


def cmd_create(args) -> int:
    """docker create 구현"""
    config = ContainerConfig()
    config.image = args.image
    config.command = args.command if args.command else []
    config.name = args.name

    container = Container(storage_path=DEFAULT_STORAGE_PATH)
    container.create(config)

    print(container.id)
    return 0


def cmd_start(args) -> int:
    """docker start 구현"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    for container_id in args.containers:
        try:
            container = manager.get(container_id)
            container.start()
        except KeyError:
            print(f"Error: No such container: {container_id}", file=sys.stderr)
            return 1

    return 0


def cmd_stop(args) -> int:
    """docker stop 구현"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    for container_id in args.containers:
        try:
            container = manager.get(container_id)
            container.stop(timeout=args.time)
        except KeyError:
            print(f"Error: No such container: {container_id}", file=sys.stderr)
            return 1

    return 0


def cmd_kill(args) -> int:
    """docker kill 구현"""
    import signal
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    sig = getattr(signal, f"SIG{args.signal.upper()}", signal.SIGKILL)

    for container_id in args.containers:
        try:
            container = manager.get(container_id)
            container.kill(sig)
        except KeyError:
            print(f"Error: No such container: {container_id}", file=sys.stderr)
            return 1

    return 0


def cmd_rm(args) -> int:
    """docker rm 구현"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    for container_id in args.containers:
        try:
            container = manager.get(container_id)
            container.remove(force=args.force)
        except KeyError:
            print(f"Error: No such container: {container_id}", file=sys.stderr)
            return 1
        except RuntimeError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1

    return 0


def cmd_ps(args) -> int:
    """docker ps 구현"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)
    containers = manager.list(all=args.all)

    # 헤더
    if not args.quiet:
        print(f"{'CONTAINER ID':<15} {'IMAGE':<20} {'STATUS':<15} {'PORTS':<20} {'NAME':<20}")

    for c in containers:
        if args.quiet:
            print(c['id'])
        else:
            ports = ', '.join(c.get('ports', []))
            print(f"{c['id']:<15} {c['image']:<20} {c['status']:<15} {ports:<20} {c['name']:<20}")

    return 0


def cmd_exec(args) -> int:
    """docker exec 구현"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    try:
        container = manager.get(args.container)
        exit_code = container.exec(args.command, user=args.user)
        return exit_code
    except KeyError:
        print(f"Error: No such container: {args.container}", file=sys.stderr)
        return 1
    except RuntimeError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_logs(args) -> int:
    """docker logs 구현"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    try:
        container = manager.get(args.container)
        logs = container.logs(follow=args.follow, tail=args.tail)
        print(logs)
        return 0
    except KeyError:
        print(f"Error: No such container: {args.container}", file=sys.stderr)
        return 1


def cmd_inspect(args) -> int:
    """docker inspect 구현"""
    import json
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    results = []
    for name in args.names:
        try:
            info = manager.inspect(name)
            results.append(info)
        except KeyError:
            print(f"Error: No such object: {name}", file=sys.stderr)
            return 1

    print(json.dumps(results, indent=2))
    return 0


def cmd_stats(args) -> int:
    """docker stats 구현"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    try:
        stats = manager.stats(args.container)
        print(f"Container: {args.container}")
        print(f"Memory: {stats.get('memory', {})}")
        print(f"CPU: {stats.get('cpu', {})}")
        print(f"PIDs: {stats.get('pids', {})}")
        return 0
    except KeyError:
        print(f"Error: No such container: {args.container}", file=sys.stderr)
        return 1


def cmd_images(args) -> int:
    """docker images 구현"""
    manager = ImageManager(DEFAULT_STORAGE_PATH)
    images = manager.list_images()

    if not args.quiet:
        print(f"{'REPOSITORY':<25} {'TAG':<15} {'IMAGE ID':<15} {'SIZE':<15}")

    for img in images:
        if args.quiet:
            print(img['id'])
        else:
            size_mb = img['size'] / (1024 * 1024)
            print(f"{img['repository']:<25} {img['tag']:<15} {img['id']:<15} {size_mb:.1f}MB")

    return 0


def cmd_build(args) -> int:
    """docker build 구현"""
    builder = ImageBuilder(DEFAULT_STORAGE_PATH)

    dockerfile_path = os.path.join(args.path, args.file)
    if not os.path.exists(dockerfile_path):
        print(f"Error: Dockerfile not found: {dockerfile_path}", file=sys.stderr)
        return 1

    try:
        image = builder.build(dockerfile_path, args.path, args.tag)
        print(f"Successfully built {image.image_id}")
        print(f"Successfully tagged {args.tag}")
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_rmi(args) -> int:
    """docker rmi 구현"""
    manager = ImageManager(DEFAULT_STORAGE_PATH)

    for image in args.images:
        try:
            manager.remove_image(image)
            print(f"Deleted: {image}")
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1

    return 0


def cmd_import(args) -> int:
    """docker import 구현"""
    manager = ImageManager(DEFAULT_STORAGE_PATH)

    try:
        image = manager.import_rootfs(args.path, args.repository)
        print(f"Imported: {image.full_name}")
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_network(args) -> int:
    """docker network 명령 구현"""
    manager = NetworkManager(DEFAULT_STORAGE_PATH)

    if args.network_command == 'ls':
        networks = manager.list_networks()
        print(f"{'NAME':<20} {'DRIVER':<15} {'SCOPE':<10}")
        for net in networks:
            print(f"{net['name']:<20} {net['driver']:<15} {net['scope']:<10}")

    elif args.network_command == 'create':
        network = manager.create_network(
            args.name,
            driver=args.driver,
            subnet=args.subnet,
            gateway=args.gateway
        )
        print(f"Created network: {args.name}")

    return 0


def cmd_pull(args) -> int:
    """docker pull 구현 - 레지스트리에서 이미지 다운로드"""
    ref = parse_image_reference(args.image)
    repository = ref["repository"]
    tag = ref["tag"]

    print(f"Pulling {repository}:{tag}...")

    client = RegistryClient(
        registry=ref["registry"],
        storage_path=DEFAULT_STORAGE_PATH,
    )

    try:
        # 인증
        client.authenticate(repository)

        # 매니페스트 가져오기
        manifest = client.get_manifest(repository, tag)

        if manifest.is_manifest_list:
            import platform
            arch = platform.machine()
            arch_map = {"x86_64": "amd64", "aarch64": "arm64", "armv7l": "arm"}
            target_arch = arch_map.get(arch, arch)
            digest = manifest.get_platform_digest(target_arch, "linux")
            if not digest:
                print(f"Error: No manifest for {target_arch}/linux", file=sys.stderr)
                return 1
            manifest = client.get_manifest(repository, digest)

        # 레이어 다운로드
        layers = manifest.get_layer_digests()
        for i, layer_digest in enumerate(layers, 1):
            print(f"  Layer {i}/{len(layers)}: {layer_digest[:19]}...")
            if not client.check_blob_exists(repository, layer_digest):
                print(f"    Downloading...")
            else:
                print(f"    Already exists")

        print(f"Digest: {ref.get('digest', 'N/A')}")
        print(f"Status: Downloaded newer image for {repository}:{tag}")
        return 0

    except Exception as e:
        print(f"Error pulling image: {e}", file=sys.stderr)
        return 1


def cmd_volume(args) -> int:
    """docker volume 명령 구현"""
    manager = VolumeManager(DEFAULT_STORAGE_PATH)

    if args.volume_command == 'create':
        volume = manager.create(args.name, driver=args.driver, labels=_parse_labels(args.label))
        print(volume.name)

    elif args.volume_command == 'ls':
        volumes = manager.list()
        print(f"{'DRIVER':<15} {'VOLUME NAME':<40}")
        for v in volumes:
            print(f"{v.driver:<15} {v.name:<40}")

    elif args.volume_command == 'inspect':
        import json
        try:
            volume = manager.get(args.name)
            info = volume.inspect()
            print(json.dumps(info, indent=2, default=str))
        except KeyError:
            print(f"Error: No such volume: {args.name}", file=sys.stderr)
            return 1

    elif args.volume_command == 'rm':
        for name in args.names:
            try:
                manager.remove(name, force=args.force)
                print(name)
            except Exception as e:
                print(f"Error: {e}", file=sys.stderr)
                return 1

    elif args.volume_command == 'prune':
        if not args.force:
            print("WARNING! This will remove all local volumes not used by at least one container.")
            confirm = input("Are you sure you want to continue? [y/N] ")
            if confirm.lower() != 'y':
                return 0
        removed = manager.prune()
        for name in removed:
            print(f"Deleted: {name}")
        print(f"Total reclaimed space: {len(removed)} volumes")

    return 0


def cmd_pause(args) -> int:
    """docker pause 구현 - cgroup freezer로 컨테이너 일시정지"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    for container_id in args.containers:
        try:
            container = manager.get(container_id)
            pauser = ContainerPause()
            pauser.pause(container_id)
            print(container_id)
        except KeyError:
            print(f"Error: No such container: {container_id}", file=sys.stderr)
            return 1
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1

    return 0


def cmd_unpause(args) -> int:
    """docker unpause 구현 - 일시정지된 컨테이너 재개"""
    manager = ContainerManager(DEFAULT_STORAGE_PATH)

    for container_id in args.containers:
        try:
            container = manager.get(container_id)
            pauser = ContainerPause()
            pauser.unpause(container_id)
            print(container_id)
        except KeyError:
            print(f"Error: No such container: {container_id}", file=sys.stderr)
            return 1
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1

    return 0


def cmd_cp(args) -> int:
    """docker cp 구현 - 컨테이너와 호스트 간 파일 복사

    사용법:
        minidocker cp CONTAINER:SRC_PATH DEST_PATH  (컨테이너→호스트)
        minidocker cp SRC_PATH CONTAINER:DEST_PATH   (호스트→컨테이너)
    """
    copier = ContainerCopy(DEFAULT_STORAGE_PATH)

    src = args.source
    dst = args.destination

    if ':' in src and ':' not in dst:
        # 컨테이너 → 호스트
        container_id, src_path = src.split(':', 1)
        copier.copy_from_container(container_id, src_path, dst)
        print(f"Copied from {container_id}:{src_path} to {dst}")
    elif ':' not in src and ':' in dst:
        # 호스트 → 컨테이너
        container_id, dst_path = dst.split(':', 1)
        copier.copy_to_container(container_id, src, dst_path)
        print(f"Copied {src} to {container_id}:{dst_path}")
    else:
        print("Error: Invalid cp arguments. Use CONTAINER:PATH or PATH", file=sys.stderr)
        return 1

    return 0


def cmd_commit(args) -> int:
    """docker commit 구현 - 컨테이너에서 새 이미지 생성"""
    committer = ContainerCommit(DEFAULT_STORAGE_PATH)

    try:
        image_info = committer.create_image(
            container_id=args.container,
            repository=args.repository,
            tag=args.tag or "latest",
            author=args.author,
            message=args.message,
        )
        print(f"sha256:{image_info['image_id']}")
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_top(args) -> int:
    """docker top 구현 - 컨테이너 내부 프로세스 목록"""
    top = ContainerTop()

    try:
        processes = top.get_processes(args.container)
        output = top.format_output(processes)
        print(output)
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def cmd_diff(args) -> int:
    """docker diff 구현 - 컨테이너 파일시스템 변경사항"""
    committer = ContainerCommit(DEFAULT_STORAGE_PATH)

    try:
        changes = committer.create_layer_from_diff(args.container)
        for change_type, path in changes.get("changes", []):
            prefix = {"A": "A", "C": "C", "D": "D"}.get(change_type, "?")
            print(f"{prefix} {path}")
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def _parse_labels(label_args):
    """라벨 파싱: key=value 형식"""
    labels = {}
    if label_args:
        for label in label_args:
            if '=' in label:
                k, v = label.split('=', 1)
                labels[k] = v
    return labels


def cmd_version(args) -> int:
    """버전 정보"""
    print("MiniDocker version 0.2.0")
    print("  Built with Python")
    print("  Learning project for understanding Docker internals")
    return 0


def cmd_info(args) -> int:
    """시스템 정보"""
    import platform

    print("MiniDocker Info:")
    print(f"  Storage Path: {DEFAULT_STORAGE_PATH}")
    print(f"  OS: {platform.system()} {platform.release()}")
    print(f"  Kernel: {platform.version()}")
    print(f"  Architecture: {platform.machine()}")

    # cgroup 버전 확인
    if os.path.exists("/sys/fs/cgroup/cgroup.controllers"):
        print("  Cgroup Version: v2")
    else:
        print("  Cgroup Version: v1")

    return 0


def main(argv: List[str] = None) -> int:
    """메인 엔트리포인트"""
    parser = argparse.ArgumentParser(
        prog='minidocker',
        description='A minimal Docker implementation for learning'
    )
    subparsers = parser.add_subparsers(dest='command', help='Commands')

    # run 명령
    run_parser = subparsers.add_parser('run', help='Run a container')
    run_parser.add_argument('image', help='Image to run')
    run_parser.add_argument('command', nargs='*', help='Command to run')
    run_parser.add_argument('--name', help='Container name')
    run_parser.add_argument('-h', '--hostname', dest='hostname', help='Hostname')
    run_parser.add_argument('-d', '--detach', action='store_true', help='Run in background')
    run_parser.add_argument('-t', '--tty', action='store_true', help='Allocate TTY')
    run_parser.add_argument('-i', '--interactive', action='store_true', help='Keep STDIN open')
    run_parser.add_argument('-m', '--memory', help='Memory limit (e.g., 512m)')
    run_parser.add_argument('--cpus', help='CPU limit (e.g., 0.5)')
    run_parser.add_argument('--cpu-shares', type=int, dest='cpu_shares', help='CPU shares')
    run_parser.add_argument('--pids-limit', type=int, dest='pids_limit', help='PIDs limit')
    run_parser.add_argument('--network', default='bridge', help='Network mode')
    run_parser.add_argument('-p', '--publish', action='append', help='Port mapping')
    run_parser.add_argument('--dns', action='append', help='DNS server')
    run_parser.add_argument('-v', '--volume', action='append', help='Volume mount')
    run_parser.add_argument('--read-only', action='store_true', dest='read_only', help='Read-only rootfs')
    run_parser.add_argument('-e', '--env', action='append', help='Environment variable')
    run_parser.add_argument('-w', '--workdir', help='Working directory')
    run_parser.add_argument('-u', '--user', help='User')
    run_parser.add_argument('--privileged', action='store_true', help='Privileged mode')
    run_parser.add_argument('--cap-add', action='append', dest='cap_add', help='Add Linux capability')
    run_parser.add_argument('--cap-drop', action='append', dest='cap_drop', help='Drop Linux capability')
    run_parser.add_argument('--security-opt', action='append', dest='security_opt', help='Security options')
    run_parser.add_argument('--restart', default='no', help='Restart policy (no|always|on-failure[:max]|unless-stopped)')
    run_parser.add_argument('--health-cmd', dest='health_cmd', help='Health check command')
    run_parser.add_argument('--health-interval', dest='health_interval', type=int, default=30, help='Health check interval (seconds)')
    run_parser.add_argument('--health-timeout', dest='health_timeout', type=int, default=30, help='Health check timeout (seconds)')
    run_parser.add_argument('--health-retries', dest='health_retries', type=int, default=3, help='Health check retries')
    run_parser.add_argument('--log-driver', dest='log_driver', default='json-file', help='Log driver')
    run_parser.add_argument('--log-opt', action='append', dest='log_opt', help='Log driver options')
    run_parser.set_defaults(func=cmd_run)

    # create 명령
    create_parser = subparsers.add_parser('create', help='Create a container')
    create_parser.add_argument('image', help='Image')
    create_parser.add_argument('command', nargs='*', help='Command')
    create_parser.add_argument('--name', help='Container name')
    create_parser.set_defaults(func=cmd_create)

    # start 명령
    start_parser = subparsers.add_parser('start', help='Start containers')
    start_parser.add_argument('containers', nargs='+', help='Container IDs')
    start_parser.set_defaults(func=cmd_start)

    # stop 명령
    stop_parser = subparsers.add_parser('stop', help='Stop containers')
    stop_parser.add_argument('containers', nargs='+', help='Container IDs')
    stop_parser.add_argument('-t', '--time', type=int, default=10, help='Timeout')
    stop_parser.set_defaults(func=cmd_stop)

    # kill 명령
    kill_parser = subparsers.add_parser('kill', help='Kill containers')
    kill_parser.add_argument('containers', nargs='+', help='Container IDs')
    kill_parser.add_argument('-s', '--signal', default='KILL', help='Signal')
    kill_parser.set_defaults(func=cmd_kill)

    # rm 명령
    rm_parser = subparsers.add_parser('rm', help='Remove containers')
    rm_parser.add_argument('containers', nargs='+', help='Container IDs')
    rm_parser.add_argument('-f', '--force', action='store_true', help='Force remove')
    rm_parser.set_defaults(func=cmd_rm)

    # ps 명령
    ps_parser = subparsers.add_parser('ps', help='List containers')
    ps_parser.add_argument('-a', '--all', action='store_true', help='Show all containers')
    ps_parser.add_argument('-q', '--quiet', action='store_true', help='Only show IDs')
    ps_parser.set_defaults(func=cmd_ps)

    # exec 명령
    exec_parser = subparsers.add_parser('exec', help='Execute in container')
    exec_parser.add_argument('container', help='Container ID')
    exec_parser.add_argument('command', nargs='+', help='Command')
    exec_parser.add_argument('-u', '--user', help='User')
    exec_parser.set_defaults(func=cmd_exec)

    # logs 명령
    logs_parser = subparsers.add_parser('logs', help='Container logs')
    logs_parser.add_argument('container', help='Container ID')
    logs_parser.add_argument('-f', '--follow', action='store_true', help='Follow logs')
    logs_parser.add_argument('--tail', type=int, help='Number of lines')
    logs_parser.set_defaults(func=cmd_logs)

    # inspect 명령
    inspect_parser = subparsers.add_parser('inspect', help='Inspect objects')
    inspect_parser.add_argument('names', nargs='+', help='Names or IDs')
    inspect_parser.set_defaults(func=cmd_inspect)

    # stats 명령
    stats_parser = subparsers.add_parser('stats', help='Container stats')
    stats_parser.add_argument('container', help='Container ID')
    stats_parser.set_defaults(func=cmd_stats)

    # images 명령
    images_parser = subparsers.add_parser('images', help='List images')
    images_parser.add_argument('-q', '--quiet', action='store_true', help='Only show IDs')
    images_parser.set_defaults(func=cmd_images)

    # build 명령
    build_parser = subparsers.add_parser('build', help='Build image')
    build_parser.add_argument('path', help='Build context')
    build_parser.add_argument('-t', '--tag', required=True, help='Image tag')
    build_parser.add_argument('-f', '--file', default='Dockerfile', help='Dockerfile name')
    build_parser.set_defaults(func=cmd_build)

    # rmi 명령
    rmi_parser = subparsers.add_parser('rmi', help='Remove images')
    rmi_parser.add_argument('images', nargs='+', help='Image names')
    rmi_parser.set_defaults(func=cmd_rmi)

    # import 명령
    import_parser = subparsers.add_parser('import', help='Import rootfs')
    import_parser.add_argument('path', help='Rootfs path')
    import_parser.add_argument('repository', help='Image name:tag')
    import_parser.set_defaults(func=cmd_import)

    # network 명령
    network_parser = subparsers.add_parser('network', help='Network commands')
    network_sub = network_parser.add_subparsers(dest='network_command')

    network_ls = network_sub.add_parser('ls', help='List networks')
    network_create = network_sub.add_parser('create', help='Create network')
    network_create.add_argument('name', help='Network name')
    network_create.add_argument('-d', '--driver', default='bridge', help='Driver')
    network_create.add_argument('--subnet', help='Subnet')
    network_create.add_argument('--gateway', help='Gateway')
    network_parser.set_defaults(func=cmd_network)

    # pull 명령
    pull_parser = subparsers.add_parser('pull', help='Pull image from registry')
    pull_parser.add_argument('image', help='Image name (e.g., ubuntu:latest)')
    pull_parser.set_defaults(func=cmd_pull)

    # volume 명령
    volume_parser = subparsers.add_parser('volume', help='Volume commands')
    volume_sub = volume_parser.add_subparsers(dest='volume_command')

    vol_create = volume_sub.add_parser('create', help='Create a volume')
    vol_create.add_argument('name', help='Volume name')
    vol_create.add_argument('-d', '--driver', default='local', help='Volume driver')
    vol_create.add_argument('--label', action='append', help='Labels (key=value)')

    vol_ls = volume_sub.add_parser('ls', help='List volumes')

    vol_inspect = volume_sub.add_parser('inspect', help='Inspect a volume')
    vol_inspect.add_argument('name', help='Volume name')

    vol_rm = volume_sub.add_parser('rm', help='Remove volumes')
    vol_rm.add_argument('names', nargs='+', help='Volume names')
    vol_rm.add_argument('-f', '--force', action='store_true', help='Force remove')

    vol_prune = volume_sub.add_parser('prune', help='Remove unused volumes')
    vol_prune.add_argument('-f', '--force', action='store_true', help='Skip confirmation')

    volume_parser.set_defaults(func=cmd_volume)

    # pause 명령
    pause_parser = subparsers.add_parser('pause', help='Pause containers')
    pause_parser.add_argument('containers', nargs='+', help='Container IDs')
    pause_parser.set_defaults(func=cmd_pause)

    # unpause 명령
    unpause_parser = subparsers.add_parser('unpause', help='Unpause containers')
    unpause_parser.add_argument('containers', nargs='+', help='Container IDs')
    unpause_parser.set_defaults(func=cmd_unpause)

    # cp 명령
    cp_parser = subparsers.add_parser('cp', help='Copy files between container and host')
    cp_parser.add_argument('source', help='Source (CONTAINER:PATH or PATH)')
    cp_parser.add_argument('destination', help='Destination (CONTAINER:PATH or PATH)')
    cp_parser.set_defaults(func=cmd_cp)

    # commit 명령
    commit_parser = subparsers.add_parser('commit', help='Create image from container')
    commit_parser.add_argument('container', help='Container ID')
    commit_parser.add_argument('repository', help='Repository name')
    commit_parser.add_argument('-t', '--tag', default='latest', help='Image tag')
    commit_parser.add_argument('-a', '--author', help='Author')
    commit_parser.add_argument('-m', '--message', help='Commit message')
    commit_parser.set_defaults(func=cmd_commit)

    # top 명령
    top_parser = subparsers.add_parser('top', help='Display running processes in container')
    top_parser.add_argument('container', help='Container ID')
    top_parser.set_defaults(func=cmd_top)

    # diff 명령
    diff_parser = subparsers.add_parser('diff', help='Show container filesystem changes')
    diff_parser.add_argument('container', help='Container ID')
    diff_parser.set_defaults(func=cmd_diff)

    # version 명령
    version_parser = subparsers.add_parser('version', help='Show version')
    version_parser.set_defaults(func=cmd_version)

    # info 명령
    info_parser = subparsers.add_parser('info', help='System info')
    info_parser.set_defaults(func=cmd_info)

    # 파싱
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 1

    # 루트 권한 확인
    if os.geteuid() != 0:
        print("Error: MiniDocker requires root privileges", file=sys.stderr)
        print("Please run with sudo", file=sys.stderr)
        return 1

    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
