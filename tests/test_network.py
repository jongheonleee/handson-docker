"""
network 모듈 테스트
"""
import unittest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.network import NetworkManager, BridgeNetwork
import ipaddress


class TestNetworkManager(unittest.TestCase):
    """네트워크 매니저 테스트"""

    def test_parse_port_mapping_simple(self):
        """단순 포트 매핑 파싱"""
        manager = NetworkManager("/tmp/test")
        host, container = manager._parse_port_mapping("8080:80")
        self.assertEqual(host, 8080)
        self.assertEqual(container, 80)

    def test_parse_port_mapping_with_ip(self):
        """IP 포함 포트 매핑 파싱"""
        manager = NetworkManager("/tmp/test")
        host, container = manager._parse_port_mapping("127.0.0.1:8080:80")
        self.assertEqual(host, 8080)
        self.assertEqual(container, 80)

    def test_parse_port_mapping_with_protocol(self):
        """프로토콜 포함 포트 매핑 파싱"""
        manager = NetworkManager("/tmp/test")
        host, container = manager._parse_port_mapping("8080:80/tcp")
        self.assertEqual(host, 8080)
        self.assertEqual(container, 80)


class TestBridgeNetwork(unittest.TestCase):
    """브릿지 네트워크 테스트"""

    def test_ip_allocation(self):
        """IP 주소 할당"""
        bridge = BridgeNetwork(subnet="172.30.0.0/16", gateway="172.30.0.1")

        # 첫 번째 할당은 게이트웨이 다음 IP
        ip1 = bridge._allocate_ip("container1")
        self.assertEqual(ip1, "172.30.0.2")

        # 두 번째 할당
        ip2 = bridge._allocate_ip("container2")
        self.assertEqual(ip2, "172.30.0.3")

    def test_ip_release(self):
        """IP 주소 해제"""
        bridge = BridgeNetwork(subnet="172.30.0.0/16", gateway="172.30.0.1")
        bridge._allocate_ip("container1")

        self.assertIn("container1", bridge.allocated_ips)
        bridge._release_ip("container1")
        self.assertNotIn("container1", bridge.allocated_ips)

    def test_mac_generation(self):
        """MAC 주소 생성"""
        bridge = BridgeNetwork()
        mac = bridge._generate_mac("abc12345")

        # 도커 MAC 프리픽스 확인
        self.assertTrue(mac.startswith("02:42:"))
        # MAC 주소 형식 확인
        parts = mac.split(':')
        self.assertEqual(len(parts), 6)

    def test_subnet_validation(self):
        """서브넷 검증"""
        bridge = BridgeNetwork(subnet="10.0.0.0/8", gateway="10.0.0.1")
        self.assertEqual(str(bridge.subnet), "10.0.0.0/8")
        self.assertEqual(str(bridge.gateway), "10.0.0.1")


class TestNetworkConfig(unittest.TestCase):
    """네트워크 설정 생성 테스트"""

    def test_create_config(self):
        """네트워크 설정 생성"""
        bridge = BridgeNetwork(name="test0", subnet="172.30.0.0/16", gateway="172.30.0.1")
        config = bridge.create("container123", {})

        self.assertIn("ip_address", config)
        self.assertIn("gateway", config)
        self.assertIn("mac_address", config)
        self.assertEqual(config["gateway"], "172.30.0.1")
        self.assertEqual(config["bridge"], "test0")


if __name__ == '__main__':
    unittest.main()
