"""
network.py - 도커 네트워크 구현

도커 네트워킹의 핵심 기술:
1. veth pair: 가상 이더넷 쌍 (컨테이너와 호스트 연결)
2. Linux bridge: 가상 스위치 (여러 컨테이너 연결)
3. iptables/NAT: 외부 네트워크 접근을 위한 주소 변환
4. Network namespace: 네트워크 스택 격리

네트워크 드라이버 종류:
- bridge (기본): 단일 호스트 내 컨테이너 연결
- host: 호스트 네트워크 직접 사용
- none: 네트워크 없음
- overlay: 멀티 호스트 네트워크 (Swarm)
- macvlan: 물리적 MAC 주소 할당

기본 bridge 네트워크 (docker0) 구조:
```
    Host
    ┌─────────────────────────────────────────┐
    │                                         │
    │   Container A          Container B      │
    │   ┌─────────┐          ┌─────────┐      │
    │   │  eth0   │          │  eth0   │      │
    │   │172.17.  │          │172.17.  │      │
    │   │  0.2    │          │  0.3    │      │
    │   └────┬────┘          └────┬────┘      │
    │        │veth-a              │veth-b     │
    │        │                    │           │
    │   ┌────┴────────────────────┴────┐      │
    │   │        docker0 bridge        │      │
    │   │        172.17.0.1            │      │
    │   └──────────────┬───────────────┘      │
    │                  │                      │
    │             iptables NAT                │
    │                  │                      │
    │   ┌──────────────┴───────────────┐      │
    │   │         eth0 (호스트)         │      │
    │   │        192.168.1.100         │      │
    │   └──────────────────────────────┘      │
    └─────────────────────────────────────────┘
```
"""

import os
import json
import subprocess
import ipaddress
from typing import Dict, List, Optional, Any
from pathlib import Path


class NetworkDriver:
    """네트워크 드라이버 기본 클래스"""

    def create(self, container_id: str, config: Dict[str, Any]) -> Dict[str, Any]:
        """네트워크 설정 생성"""
        raise NotImplementedError

    def connect(self, container_id: str, pid: int) -> None:
        """컨테이너를 네트워크에 연결"""
        raise NotImplementedError

    def disconnect(self, container_id: str) -> None:
        """컨테이너를 네트워크에서 분리"""
        raise NotImplementedError


class BridgeNetwork(NetworkDriver):
    """
    Bridge 네트워크 드라이버

    도커의 기본 네트워크 모드입니다.
    가상 브릿지(docker0)를 생성하고 컨테이너들을 연결합니다.

    동작 원리:
    1. 브릿지 인터페이스 생성 (ip link add ... type bridge)
    2. 브릿지에 IP 할당 (게이트웨이)
    3. veth pair 생성 (가상 이더넷 쌍)
    4. veth 한쪽은 브릿지에, 다른쪽은 컨테이너 namespace에 연결
    5. iptables로 NAT 설정 (MASQUERADE)
    """

    def __init__(self, name: str = "minidocker0",
                 subnet: str = "172.30.0.0/16",
                 gateway: str = "172.30.0.1"):
        self.name = name
        self.subnet = ipaddress.ip_network(subnet)
        self.gateway = ipaddress.ip_address(gateway)
        self.allocated_ips: Dict[str, str] = {}
        self._next_ip = int(self.gateway) + 1

    def setup_bridge(self) -> None:
        """
        브릿지 인터페이스 생성 및 설정

        이것은 docker daemon이 시작될 때 한 번 실행됩니다.
        """
        # 1. 브릿지 인터페이스 생성
        # ip link add minidocker0 type bridge
        self._run_cmd(f"ip link add {self.name} type bridge")

        # 2. 브릿지에 IP 주소 할당 (게이트웨이)
        # ip addr add 172.30.0.1/16 dev minidocker0
        self._run_cmd(f"ip addr add {self.gateway}/{self.subnet.prefixlen} dev {self.name}")

        # 3. 브릿지 활성화
        # ip link set minidocker0 up
        self._run_cmd(f"ip link set {self.name} up")

        # 4. IP 포워딩 활성화
        # echo 1 > /proc/sys/net/ipv4/ip_forward
        self._run_cmd("sysctl -w net.ipv4.ip_forward=1")

        # 5. iptables NAT 규칙 추가 (MASQUERADE)
        # 컨테이너가 외부와 통신할 수 있도록 함
        # iptables -t nat -A POSTROUTING -s 172.30.0.0/16 ! -o minidocker0 -j MASQUERADE
        self._run_cmd(
            f"iptables -t nat -A POSTROUTING -s {self.subnet} ! -o {self.name} -j MASQUERADE"
        )

    def _allocate_ip(self, container_id: str) -> str:
        """컨테이너에 IP 주소 할당"""
        ip = str(ipaddress.ip_address(self._next_ip))
        self._next_ip += 1
        self.allocated_ips[container_id] = ip
        return ip

    def _release_ip(self, container_id: str) -> None:
        """IP 주소 해제"""
        if container_id in self.allocated_ips:
            del self.allocated_ips[container_id]

    def create(self, container_id: str, config: Dict[str, Any]) -> Dict[str, Any]:
        """
        컨테이너 네트워크 설정 생성

        Returns:
            네트워크 설정 정보 (IP, 게이트웨이, MAC 등)
        """
        ip = self._allocate_ip(container_id)

        return {
            "ip_address": ip,
            "gateway": str(self.gateway),
            "subnet": str(self.subnet),
            "mac_address": self._generate_mac(container_id),
            "bridge": self.name,
            "veth_host": f"veth{container_id[:8]}",
            "veth_container": "eth0",
        }

    def _generate_mac(self, container_id: str) -> str:
        """컨테이너 ID로부터 MAC 주소 생성"""
        # 02:42:는 도커의 MAC 프리픽스 (로컬 관리 주소)
        mac_suffix = container_id[:8]
        return f"02:42:{mac_suffix[0:2]}:{mac_suffix[2:4]}:{mac_suffix[4:6]}:{mac_suffix[6:8]}"

    def connect(self, container_id: str, pid: int, network_config: Dict[str, Any]) -> None:
        """
        컨테이너를 브릿지 네트워크에 연결

        veth pair를 생성하고 한쪽은 브릿지에, 다른쪽은
        컨테이너의 network namespace에 연결합니다.

        Args:
            container_id: 컨테이너 ID
            pid: 컨테이너 메인 프로세스 PID
            network_config: create()에서 반환된 네트워크 설정
        """
        veth_host = network_config["veth_host"]
        veth_container = network_config["veth_container"]
        ip_address = network_config["ip_address"]
        gateway = network_config["gateway"]
        mac = network_config["mac_address"]

        # 1. veth pair 생성
        # ip link add veth123 type veth peer name eth0
        self._run_cmd(
            f"ip link add {veth_host} type veth peer name {veth_container}"
        )

        # 2. 호스트측 veth를 브릿지에 연결
        # ip link set veth123 master minidocker0
        self._run_cmd(f"ip link set {veth_host} master {self.name}")

        # 3. 호스트측 veth 활성화
        # ip link set veth123 up
        self._run_cmd(f"ip link set {veth_host} up")

        # 4. 컨테이너측 veth를 컨테이너의 network namespace로 이동
        # ip link set eth0 netns <pid>
        self._run_cmd(f"ip link set {veth_container} netns {pid}")

        # 5. 컨테이너 namespace 내에서 설정
        # nsenter를 사용하여 컨테이너의 network namespace에서 명령 실행
        ns_exec = f"nsenter -t {pid} -n"

        # 5.1 MAC 주소 설정
        self._run_cmd(f"{ns_exec} ip link set {veth_container} address {mac}")

        # 5.2 IP 주소 설정
        # ip addr add 172.30.0.2/16 dev eth0
        self._run_cmd(
            f"{ns_exec} ip addr add {ip_address}/{self.subnet.prefixlen} dev {veth_container}"
        )

        # 5.3 인터페이스 활성화
        self._run_cmd(f"{ns_exec} ip link set {veth_container} up")

        # 5.4 loopback 활성화
        self._run_cmd(f"{ns_exec} ip link set lo up")

        # 5.5 기본 게이트웨이 설정
        # ip route add default via 172.30.0.1
        self._run_cmd(f"{ns_exec} ip route add default via {gateway}")

    def disconnect(self, container_id: str) -> None:
        """
        컨테이너를 네트워크에서 분리

        호스트측 veth를 삭제하면 pair인 컨테이너측도 자동 삭제됩니다.
        """
        if container_id in self.allocated_ips:
            veth_host = f"veth{container_id[:8]}"

            # veth 삭제
            self._run_cmd(f"ip link delete {veth_host}", ignore_error=True)

            # IP 해제
            self._release_ip(container_id)

    def cleanup(self) -> None:
        """브릿지 네트워크 정리"""
        # iptables 규칙 제거
        self._run_cmd(
            f"iptables -t nat -D POSTROUTING -s {self.subnet} ! -o {self.name} -j MASQUERADE",
            ignore_error=True
        )

        # 브릿지 삭제
        self._run_cmd(f"ip link set {self.name} down", ignore_error=True)
        self._run_cmd(f"ip link delete {self.name}", ignore_error=True)

    def _run_cmd(self, cmd: str, ignore_error: bool = False) -> str:
        """쉘 명령 실행"""
        result = subprocess.run(
            cmd.split(),
            capture_output=True,
            text=True
        )
        if result.returncode != 0 and not ignore_error:
            raise RuntimeError(f"Command failed: {cmd}\n{result.stderr}")
        return result.stdout


class HostNetwork(NetworkDriver):
    """
    Host 네트워크 드라이버

    docker run --network=host 옵션의 구현입니다.
    컨테이너가 호스트의 네트워크 스택을 직접 사용합니다.

    특징:
    - 네트워크 격리 없음 (CLONE_NEWNET 사용 안 함)
    - 호스트의 모든 네트워크 인터페이스 접근 가능
    - 포트 매핑 불필요 (호스트 포트 직접 사용)
    - 성능 최적화 (네트워크 NAT 오버헤드 없음)
    """

    def create(self, container_id: str, config: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "mode": "host",
            "message": "Using host network stack"
        }

    def connect(self, container_id: str, pid: int, network_config: Dict[str, Any] = None) -> None:
        # Host 모드는 network namespace를 생성하지 않으므로
        # 별도의 연결 작업이 필요 없음
        pass

    def disconnect(self, container_id: str) -> None:
        pass


class NoneNetwork(NetworkDriver):
    """
    None 네트워크 드라이버

    docker run --network=none 옵션의 구현입니다.
    네트워크 연결 없이 컨테이너 실행.

    특징:
    - loopback(lo) 인터페이스만 존재
    - 외부 네트워크 접근 불가
    - 보안상 완전 격리 필요시 사용
    """

    def create(self, container_id: str, config: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "mode": "none",
            "message": "No network connectivity"
        }

    def connect(self, container_id: str, pid: int, network_config: Dict[str, Any] = None) -> None:
        # loopback만 활성화
        subprocess.run(
            f"nsenter -t {pid} -n ip link set lo up".split(),
            capture_output=True
        )

    def disconnect(self, container_id: str) -> None:
        pass


class PortMapping:
    """
    포트 매핑 관리

    docker run -p 8080:80 옵션의 구현입니다.
    iptables DNAT를 사용하여 호스트 포트를 컨테이너 포트로 포워딩합니다.

    동작 원리:
    1. PREROUTING 체인에서 DNAT로 목적지 변경
    2. FORWARD 체인에서 패킷 허용

    예: -p 8080:80
    호스트:8080 → 컨테이너:80
    """

    def __init__(self):
        self.mappings: Dict[str, List[Dict]] = {}  # container_id -> port mappings

    def add_mapping(self, container_id: str, host_port: int,
                   container_port: int, container_ip: str,
                   protocol: str = "tcp") -> None:
        """
        포트 매핑 추가

        Args:
            container_id: 컨테이너 ID
            host_port: 호스트 포트
            container_port: 컨테이너 포트
            container_ip: 컨테이너 IP
            protocol: 프로토콜 (tcp/udp)
        """
        # DNAT 규칙 추가: 호스트포트 → 컨테이너IP:컨테이너포트
        # iptables -t nat -A PREROUTING -p tcp --dport 8080 -j DNAT --to-destination 172.30.0.2:80
        cmd = (
            f"iptables -t nat -A PREROUTING "
            f"-p {protocol} --dport {host_port} "
            f"-j DNAT --to-destination {container_ip}:{container_port}"
        )
        subprocess.run(cmd.split(), capture_output=True)

        # 로컬호스트에서도 접근 가능하도록 OUTPUT 체인에도 추가
        cmd = (
            f"iptables -t nat -A OUTPUT "
            f"-p {protocol} --dport {host_port} "
            f"-j DNAT --to-destination {container_ip}:{container_port}"
        )
        subprocess.run(cmd.split(), capture_output=True)

        # FORWARD 체인에서 트래픽 허용
        cmd = (
            f"iptables -A FORWARD "
            f"-p {protocol} -d {container_ip} --dport {container_port} "
            f"-j ACCEPT"
        )
        subprocess.run(cmd.split(), capture_output=True)

        # 매핑 기록
        if container_id not in self.mappings:
            self.mappings[container_id] = []

        self.mappings[container_id].append({
            "host_port": host_port,
            "container_port": container_port,
            "container_ip": container_ip,
            "protocol": protocol,
        })

    def remove_mapping(self, container_id: str) -> None:
        """컨테이너의 모든 포트 매핑 제거"""
        if container_id not in self.mappings:
            return

        for mapping in self.mappings[container_id]:
            host_port = mapping["host_port"]
            container_port = mapping["container_port"]
            container_ip = mapping["container_ip"]
            protocol = mapping["protocol"]

            # DNAT 규칙 제거
            cmd = (
                f"iptables -t nat -D PREROUTING "
                f"-p {protocol} --dport {host_port} "
                f"-j DNAT --to-destination {container_ip}:{container_port}"
            )
            subprocess.run(cmd.split(), capture_output=True)

            cmd = (
                f"iptables -t nat -D OUTPUT "
                f"-p {protocol} --dport {host_port} "
                f"-j DNAT --to-destination {container_ip}:{container_port}"
            )
            subprocess.run(cmd.split(), capture_output=True)

            # FORWARD 규칙 제거
            cmd = (
                f"iptables -D FORWARD "
                f"-p {protocol} -d {container_ip} --dport {container_port} "
                f"-j ACCEPT"
            )
            subprocess.run(cmd.split(), capture_output=True)

        del self.mappings[container_id]


class NetworkManager:
    """
    네트워크 관리자

    여러 네트워크 드라이버를 관리하고
    컨테이너 네트워크 설정을 조율합니다.
    """

    def __init__(self, storage_path: str = "/var/lib/minidocker"):
        self.storage_path = storage_path
        self.networks_path = os.path.join(storage_path, "networks")
        self.drivers: Dict[str, NetworkDriver] = {}
        self.port_mapping = PortMapping()

        # 기본 드라이버 등록
        self._register_default_drivers()

    def _register_default_drivers(self) -> None:
        """기본 네트워크 드라이버 등록"""
        self.drivers["bridge"] = BridgeNetwork()
        self.drivers["host"] = HostNetwork()
        self.drivers["none"] = NoneNetwork()

    def create_network(self, name: str, driver: str = "bridge",
                       subnet: str = None, gateway: str = None) -> Dict[str, Any]:
        """
        사용자 정의 네트워크 생성

        docker network create 명령의 구현입니다.
        """
        os.makedirs(self.networks_path, exist_ok=True)

        network_config = {
            "name": name,
            "driver": driver,
            "subnet": subnet,
            "gateway": gateway,
            "containers": {},
        }

        config_path = os.path.join(self.networks_path, f"{name}.json")
        with open(config_path, 'w') as f:
            json.dump(network_config, f, indent=2)

        # 브릿지 드라이버인 경우 브릿지 생성
        if driver == "bridge" and subnet:
            bridge = BridgeNetwork(name=f"br-{name[:12]}", subnet=subnet,
                                   gateway=gateway or str(ipaddress.ip_network(subnet)[1]))
            bridge.setup_bridge()
            self.drivers[name] = bridge

        return network_config

    def list_networks(self) -> List[Dict[str, Any]]:
        """
        모든 네트워크 목록

        docker network ls 명령의 구현입니다.
        """
        networks = []

        # 기본 네트워크
        networks.append({"name": "bridge", "driver": "bridge", "scope": "local"})
        networks.append({"name": "host", "driver": "host", "scope": "local"})
        networks.append({"name": "none", "driver": "null", "scope": "local"})

        # 사용자 정의 네트워크
        if os.path.exists(self.networks_path):
            for filename in os.listdir(self.networks_path):
                if filename.endswith('.json'):
                    with open(os.path.join(self.networks_path, filename)) as f:
                        config = json.load(f)
                        networks.append({
                            "name": config["name"],
                            "driver": config["driver"],
                            "scope": "local",
                        })

        return networks

    def connect_container(self, container_id: str, pid: int,
                         network: str = "bridge",
                         port_mappings: List[str] = None) -> Dict[str, Any]:
        """
        컨테이너를 네트워크에 연결

        Args:
            container_id: 컨테이너 ID
            pid: 컨테이너 프로세스 PID
            network: 네트워크 이름
            port_mappings: 포트 매핑 리스트 (예: ["8080:80", "443:443"])

        Returns:
            네트워크 설정 정보
        """
        driver = self.drivers.get(network)
        if not driver:
            raise ValueError(f"Unknown network: {network}")

        # 네트워크 설정 생성
        network_config = driver.create(container_id, {})

        # 컨테이너 연결
        driver.connect(container_id, pid, network_config)

        # 포트 매핑 설정
        if port_mappings and "ip_address" in network_config:
            for mapping in port_mappings:
                host_port, container_port = self._parse_port_mapping(mapping)
                self.port_mapping.add_mapping(
                    container_id,
                    host_port,
                    container_port,
                    network_config["ip_address"]
                )

        return network_config

    def disconnect_container(self, container_id: str, network: str = "bridge") -> None:
        """컨테이너를 네트워크에서 분리"""
        driver = self.drivers.get(network)
        if driver:
            driver.disconnect(container_id)

        # 포트 매핑 제거
        self.port_mapping.remove_mapping(container_id)

    def _parse_port_mapping(self, mapping: str) -> tuple:
        """
        포트 매핑 문자열 파싱

        형식: [host_ip:]host_port:container_port[/protocol]

        예:
        - "8080:80" → (8080, 80)
        - "127.0.0.1:8080:80" → (8080, 80)
        - "8080:80/tcp" → (8080, 80)
        """
        # 프로토콜 제거
        if '/' in mapping:
            mapping = mapping.split('/')[0]

        parts = mapping.split(':')

        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
        elif len(parts) == 3:
            return int(parts[1]), int(parts[2])
        else:
            raise ValueError(f"Invalid port mapping: {mapping}")


def setup_resolv_conf(rootfs: str, dns_servers: List[str] = None) -> None:
    """
    컨테이너의 DNS 설정

    /etc/resolv.conf 파일을 생성하여 DNS 서버를 설정합니다.
    docker run --dns 옵션의 구현입니다.

    Args:
        rootfs: 컨테이너 루트 파일시스템 경로
        dns_servers: DNS 서버 IP 리스트 (기본: 8.8.8.8, 8.8.4.4)
    """
    if dns_servers is None:
        dns_servers = ["8.8.8.8", "8.8.4.4"]

    resolv_path = os.path.join(rootfs, "etc", "resolv.conf")
    os.makedirs(os.path.dirname(resolv_path), exist_ok=True)

    with open(resolv_path, 'w') as f:
        for server in dns_servers:
            f.write(f"nameserver {server}\n")


def setup_hosts(rootfs: str, hostname: str, container_ip: str,
                extra_hosts: Dict[str, str] = None) -> None:
    """
    컨테이너의 /etc/hosts 설정

    docker run --add-host 옵션의 구현입니다.

    Args:
        rootfs: 컨테이너 루트 파일시스템 경로
        hostname: 컨테이너 호스트명
        container_ip: 컨테이너 IP
        extra_hosts: 추가 호스트 엔트리 {호스트명: IP}
    """
    hosts_path = os.path.join(rootfs, "etc", "hosts")
    os.makedirs(os.path.dirname(hosts_path), exist_ok=True)

    with open(hosts_path, 'w') as f:
        f.write("127.0.0.1\tlocalhost\n")
        f.write("::1\tlocalhost ip6-localhost ip6-loopback\n")
        f.write(f"{container_ip}\t{hostname}\n")

        if extra_hosts:
            for host, ip in extra_hosts.items():
                f.write(f"{ip}\t{host}\n")
