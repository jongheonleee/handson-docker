"""
security 모듈 테스트 - Linux Capabilities & Seccomp

컨테이너 보안의 핵심 기술을 테스트합니다:
1. Linux Capabilities: root 권한의 세분화
2. Seccomp BPF: 시스템 콜 필터링
"""
import unittest
import sys
import os
import json
import tempfile
import shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.security import (
    # Capabilities
    CapabilityManager,
    DEFAULT_CAPABILITIES,
    ALL_CAPABILITIES,
    DANGEROUS_CAPABILITIES,
    # Seccomp
    SeccompProfile,
    DEFAULT_SECCOMP_PROFILE,
    SeccompAction,
    # AppArmor
    AppArmorProfile,
)


class TestCapabilityManager(unittest.TestCase):
    """Linux Capabilities 관리 테스트"""

    def test_default_capabilities(self):
        """도커 기본 capability 목록 확인

        도커는 root 권한을 세분화하여 필요한 것만 부여합니다.
        기본적으로 부여되는 capabilities:
        - CAP_CHOWN: 파일 소유자 변경
        - CAP_NET_BIND_SERVICE: 1024 미만 포트 바인드
        - CAP_KILL: 프로세스 시그널 전송
        - CAP_SETUID/SETGID: UID/GID 변경
        등등
        """
        self.assertIn("CAP_CHOWN", DEFAULT_CAPABILITIES)
        self.assertIn("CAP_NET_BIND_SERVICE", DEFAULT_CAPABILITIES)
        self.assertIn("CAP_KILL", DEFAULT_CAPABILITIES)
        self.assertIn("CAP_SETUID", DEFAULT_CAPABILITIES)
        self.assertIn("CAP_SETGID", DEFAULT_CAPABILITIES)
        self.assertIn("CAP_SETFCAP", DEFAULT_CAPABILITIES)

    def test_dangerous_capabilities(self):
        """위험한 capability 목록 확인

        이 capabilities는 기본적으로 제거되며,
        --privileged 모드에서만 부여됩니다.
        - CAP_SYS_ADMIN: 가장 위험한 capability (마운트, namespace 조작 등)
        - CAP_NET_ADMIN: 네트워크 설정 변경
        - CAP_SYS_PTRACE: 다른 프로세스 추적/디버깅
        """
        self.assertIn("CAP_SYS_ADMIN", DANGEROUS_CAPABILITIES)
        self.assertIn("CAP_NET_ADMIN", DANGEROUS_CAPABILITIES)
        self.assertIn("CAP_SYS_PTRACE", DANGEROUS_CAPABILITIES)
        self.assertIn("CAP_SYS_RAWIO", DANGEROUS_CAPABILITIES)

        # 위험한 capabilities는 기본 목록에 포함되면 안 됨
        for cap in DANGEROUS_CAPABILITIES:
            self.assertNotIn(cap, DEFAULT_CAPABILITIES,
                             f"{cap} should not be in default capabilities")

    def test_manager_initialization(self):
        """CapabilityManager 초기화"""
        mgr = CapabilityManager()
        self.assertEqual(mgr.effective, set(DEFAULT_CAPABILITIES))
        self.assertEqual(mgr.permitted, set(DEFAULT_CAPABILITIES))
        self.assertEqual(mgr.inheritable, set())
        self.assertEqual(mgr.ambient, set())

    def test_add_capability(self):
        """capability 추가 (docker run --cap-add)"""
        mgr = CapabilityManager()
        mgr.add("CAP_NET_ADMIN")
        self.assertIn("CAP_NET_ADMIN", mgr.effective)
        self.assertIn("CAP_NET_ADMIN", mgr.permitted)

    def test_drop_capability(self):
        """capability 제거 (docker run --cap-drop)"""
        mgr = CapabilityManager()
        self.assertIn("CAP_CHOWN", mgr.effective)
        mgr.drop("CAP_CHOWN")
        self.assertNotIn("CAP_CHOWN", mgr.effective)
        self.assertNotIn("CAP_CHOWN", mgr.permitted)

    def test_drop_all(self):
        """모든 capability 제거 (docker run --cap-drop=ALL)"""
        mgr = CapabilityManager()
        mgr.drop_all()
        self.assertEqual(len(mgr.effective), 0)
        self.assertEqual(len(mgr.permitted), 0)

    def test_add_all(self):
        """모든 capability 추가 (docker run --cap-add=ALL / --privileged)"""
        mgr = CapabilityManager()
        mgr.add_all()
        for cap in ALL_CAPABILITIES:
            self.assertIn(cap, mgr.effective)

    def test_privileged_mode(self):
        """privileged 모드 (docker run --privileged)"""
        mgr = CapabilityManager(privileged=True)
        for cap in ALL_CAPABILITIES:
            self.assertIn(cap, mgr.effective)
            self.assertIn(cap, mgr.permitted)

    def test_to_bitmask(self):
        """capability를 커널 bitmask로 변환"""
        mgr = CapabilityManager()
        bitmask = mgr.to_bitmask()
        self.assertIsInstance(bitmask, int)
        self.assertGreater(bitmask, 0)

    def test_from_list(self):
        """리스트에서 CapabilityManager 생성"""
        caps = ["CAP_CHOWN", "CAP_KILL"]
        mgr = CapabilityManager.from_list(caps)
        self.assertEqual(mgr.effective, set(caps))
        self.assertEqual(mgr.permitted, set(caps))

    def test_invalid_capability(self):
        """존재하지 않는 capability 처리"""
        mgr = CapabilityManager()
        with self.assertRaises(ValueError):
            mgr.add("CAP_INVALID_NONEXISTENT")

    def test_get_cap_number(self):
        """capability 이름에서 커널 번호 조회"""
        mgr = CapabilityManager()
        # CAP_CHOWN = 0
        self.assertEqual(mgr.get_cap_number("CAP_CHOWN"), 0)
        # CAP_KILL = 5
        self.assertEqual(mgr.get_cap_number("CAP_KILL"), 5)
        # CAP_NET_BIND_SERVICE = 10
        self.assertEqual(mgr.get_cap_number("CAP_NET_BIND_SERVICE"), 10)

    def test_to_dict(self):
        """직렬화 테스트"""
        mgr = CapabilityManager()
        data = mgr.to_dict()
        self.assertIn("effective", data)
        self.assertIn("permitted", data)
        self.assertIn("inheritable", data)
        self.assertIn("ambient", data)
        self.assertIsInstance(data["effective"], list)


class TestSeccompProfile(unittest.TestCase):
    """Seccomp BPF 프로파일 테스트"""

    def test_default_profile_exists(self):
        """기본 seccomp 프로파일 존재 확인"""
        profile = DEFAULT_SECCOMP_PROFILE
        self.assertIsNotNone(profile)
        self.assertIn("defaultAction", profile)
        self.assertIn("syscalls", profile)

    def test_default_action_is_errno(self):
        """기본 동작은 SCMP_ACT_ERRNO (시스템 콜 차단)

        도커는 화이트리스트 방식을 사용합니다:
        기본적으로 모든 시스템 콜을 차단하고,
        허용된 것만 통과시킵니다.
        """
        profile = DEFAULT_SECCOMP_PROFILE
        self.assertEqual(profile["defaultAction"], "SCMP_ACT_ERRNO")

    def test_allowed_syscalls(self):
        """기본 허용 시스템 콜 확인

        컨테이너에서 필수적인 시스템 콜:
        - read/write: 파일 I/O
        - open/close: 파일 관리
        - fork/clone: 프로세스 생성
        - execve: 프로그램 실행
        - mmap: 메모리 매핑
        """
        profile = SeccompProfile()
        allowed = profile.get_allowed_syscalls()

        self.assertIn("read", allowed)
        self.assertIn("write", allowed)
        self.assertIn("open", allowed)
        self.assertIn("close", allowed)
        self.assertIn("execve", allowed)
        self.assertIn("mmap", allowed)
        self.assertIn("fork", allowed)
        self.assertIn("clone", allowed)

    def test_blocked_syscalls(self):
        """기본 차단 시스템 콜 확인

        보안상 위험한 시스템 콜:
        - reboot: 호스트 재부팅
        - kexec_load: 커널 교체
        - mount: 파일시스템 마운트 (namespace 밖에서)
        - ptrace: 프로세스 추적
        - keyctl: 커널 키링 조작
        """
        profile = SeccompProfile()
        blocked = profile.get_blocked_syscalls()

        self.assertIn("reboot", blocked)
        self.assertIn("kexec_load", blocked)
        self.assertIn("keyctl", blocked)
        self.assertIn("acct", blocked)

    def test_add_allowed_syscall(self):
        """시스템 콜 허용 추가"""
        profile = SeccompProfile()
        profile.allow_syscall("my_custom_syscall")
        self.assertIn("my_custom_syscall", profile.get_allowed_syscalls())

    def test_block_syscall(self):
        """시스템 콜 차단 추가"""
        profile = SeccompProfile()
        profile.block_syscall("open")
        self.assertIn("open", profile.get_blocked_syscalls())

    def test_to_json(self):
        """프로파일 JSON 직렬화"""
        profile = SeccompProfile()
        json_str = profile.to_json()
        data = json.loads(json_str)
        self.assertIn("defaultAction", data)
        self.assertIn("syscalls", data)

    def test_from_file(self):
        """파일에서 프로파일 로드"""
        temp_dir = tempfile.mkdtemp()
        try:
            profile_path = os.path.join(temp_dir, "seccomp.json")
            data = {
                "defaultAction": "SCMP_ACT_ERRNO",
                "syscalls": [
                    {
                        "names": ["read", "write"],
                        "action": "SCMP_ACT_ALLOW"
                    }
                ]
            }
            with open(profile_path, 'w') as f:
                json.dump(data, f)

            profile = SeccompProfile.from_file(profile_path)
            allowed = profile.get_allowed_syscalls()
            self.assertIn("read", allowed)
            self.assertIn("write", allowed)
        finally:
            shutil.rmtree(temp_dir)

    def test_seccomp_actions(self):
        """Seccomp 액션 상수 확인"""
        self.assertEqual(SeccompAction.ALLOW, "SCMP_ACT_ALLOW")
        self.assertEqual(SeccompAction.ERRNO, "SCMP_ACT_ERRNO")
        self.assertEqual(SeccompAction.KILL, "SCMP_ACT_KILL")
        self.assertEqual(SeccompAction.TRAP, "SCMP_ACT_TRAP")
        self.assertEqual(SeccompAction.LOG, "SCMP_ACT_LOG")

    def test_privileged_profile(self):
        """privileged 모드 프로파일 (제한 없음)"""
        profile = SeccompProfile(privileged=True)
        self.assertEqual(profile.default_action, SeccompAction.ALLOW)


class TestAppArmorProfile(unittest.TestCase):
    """AppArmor 프로파일 테스트"""

    def test_default_profile(self):
        """기본 AppArmor 프로파일"""
        profile = AppArmorProfile()
        self.assertEqual(profile.name, "minidocker-default")

    def test_profile_rules(self):
        """프로파일 규칙 확인"""
        profile = AppArmorProfile()
        rules = profile.get_rules()

        # 파일 접근 규칙이 있어야 함
        self.assertTrue(any("deny" in r and "/proc" in r for r in rules))
        # 네트워크 규칙
        self.assertTrue(any("network" in r for r in rules))

    def test_unconfined_mode(self):
        """unconfined 모드 (docker run --security-opt apparmor=unconfined)"""
        profile = AppArmorProfile(unconfined=True)
        self.assertTrue(profile.is_unconfined)

    def test_generate_profile_text(self):
        """프로파일 텍스트 생성"""
        profile = AppArmorProfile()
        text = profile.generate()
        self.assertIn("profile", text)
        self.assertIn("minidocker-default", text)


if __name__ == '__main__':
    unittest.main()
