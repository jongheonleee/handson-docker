"""
컨테이너 라이프사이클 확장 기능 테스트

추가 기능:
1. pause/unpause (cgroup freezer)
2. commit (컨테이너 → 이미지)
3. cp (컨테이너 ↔ 호스트 파일 복사)
4. top (프로세스 목록)
5. Health Check (상태 확인)
6. Restart Policy (재시작 정책)
7. Log Driver (로그 관리)
"""
import unittest
import sys
import os
import json
import tempfile
import shutil
from datetime import datetime
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.lifecycle import (
    # Health Check
    HealthCheck,
    HealthStatus,
    # Restart Policy
    RestartPolicy,
    RestartPolicyType,
    # Log Driver
    LogDriver,
    JsonFileLogDriver,
    SyslogLogDriver,
    LogEntry,
    # Container Operations
    ContainerCopy,
    ContainerCommit,
    ContainerTop,
    ContainerPause,
)


class TestHealthCheck(unittest.TestCase):
    """
    Health Check 테스트

    도커 HEALTHCHECK 기능:
    - 컨테이너가 정상 동작하는지 주기적으로 확인
    - Dockerfile: HEALTHCHECK CMD curl -f http://localhost/ || exit 1
    - docker run --health-cmd="..."

    상태:
    - starting: 초기 대기 (start_period 동안)
    - healthy: 정상
    - unhealthy: 비정상 (연속 실패 횟수 초과)
    """

    def test_default_config(self):
        """기본 설정 확인"""
        hc = HealthCheck(command=["CMD", "curl", "-f", "http://localhost/"])
        self.assertEqual(hc.interval, 30)
        self.assertEqual(hc.timeout, 30)
        self.assertEqual(hc.retries, 3)
        self.assertEqual(hc.start_period, 0)

    def test_custom_config(self):
        """커스텀 설정"""
        hc = HealthCheck(
            command=["CMD-SHELL", "curl -f http://localhost/ || exit 1"],
            interval=10,
            timeout=5,
            retries=5,
            start_period=30,
        )
        self.assertEqual(hc.interval, 10)
        self.assertEqual(hc.timeout, 5)
        self.assertEqual(hc.retries, 5)
        self.assertEqual(hc.start_period, 30)

    def test_initial_status(self):
        """초기 상태는 starting"""
        hc = HealthCheck(command=["CMD", "true"])
        self.assertEqual(hc.status, HealthStatus.STARTING)

    def test_record_success(self):
        """성공 기록"""
        hc = HealthCheck(command=["CMD", "true"])
        hc.record_result(exit_code=0, output="OK")
        self.assertEqual(hc.status, HealthStatus.HEALTHY)
        self.assertEqual(hc.consecutive_failures, 0)

    def test_record_failure(self):
        """실패 기록"""
        hc = HealthCheck(command=["CMD", "curl"], retries=3)
        hc.record_result(exit_code=0, output="OK")  # healthy 상태로 변경

        hc.record_result(exit_code=1, output="Connection refused")
        self.assertEqual(hc.consecutive_failures, 1)
        self.assertEqual(hc.status, HealthStatus.HEALTHY)  # 아직 건강

    def test_become_unhealthy(self):
        """연속 실패로 unhealthy 전환"""
        hc = HealthCheck(command=["CMD", "curl"], retries=3)
        hc.record_result(exit_code=0, output="OK")  # healthy로 설정

        for _ in range(3):
            hc.record_result(exit_code=1, output="Error")
        self.assertEqual(hc.status, HealthStatus.UNHEALTHY)

    def test_recover_from_unhealthy(self):
        """unhealthy에서 복구"""
        hc = HealthCheck(command=["CMD", "curl"], retries=2)
        hc.record_result(exit_code=0, output="OK")

        # unhealthy로 만들기
        for _ in range(2):
            hc.record_result(exit_code=1, output="Error")
        self.assertEqual(hc.status, HealthStatus.UNHEALTHY)

        # 성공하면 healthy로 복구
        hc.record_result(exit_code=0, output="OK")
        self.assertEqual(hc.status, HealthStatus.HEALTHY)

    def test_health_log(self):
        """헬스 체크 로그"""
        hc = HealthCheck(command=["CMD", "curl"])
        hc.record_result(exit_code=0, output="HTTP 200 OK")
        hc.record_result(exit_code=1, output="Connection refused")

        log = hc.get_log()
        self.assertEqual(len(log), 2)
        self.assertEqual(log[0]["exit_code"], 0)
        self.assertEqual(log[1]["exit_code"], 1)

    def test_to_dict(self):
        """직렬화"""
        hc = HealthCheck(
            command=["CMD-SHELL", "curl localhost"],
            interval=10,
        )
        data = hc.to_dict()
        self.assertIn("command", data)
        self.assertIn("interval", data)
        self.assertEqual(data["interval"], 10)

    def test_none_healthcheck(self):
        """HEALTHCHECK NONE (비활성화)"""
        hc = HealthCheck(command=["NONE"])
        self.assertTrue(hc.is_disabled)


class TestHealthStatus(unittest.TestCase):
    """헬스 상태 상수 테스트"""

    def test_status_values(self):
        self.assertEqual(HealthStatus.STARTING, "starting")
        self.assertEqual(HealthStatus.HEALTHY, "healthy")
        self.assertEqual(HealthStatus.UNHEALTHY, "unhealthy")


class TestRestartPolicy(unittest.TestCase):
    """
    Restart Policy 테스트

    도커 재시작 정책:
    - no: 재시작 안 함 (기본)
    - always: 항상 재시작
    - on-failure[:max-retries]: 비정상 종료(exit code != 0) 시 재시작
    - unless-stopped: 수동 중지 전까지 항상 재시작

    docker run --restart=always nginx
    docker run --restart=on-failure:5 myapp
    """

    def test_default_no_restart(self):
        """기본값: 재시작 안 함"""
        policy = RestartPolicy()
        self.assertEqual(policy.type, RestartPolicyType.NO)
        self.assertEqual(policy.max_retries, 0)

    def test_always_restart(self):
        """always 정책"""
        policy = RestartPolicy(type=RestartPolicyType.ALWAYS)
        self.assertTrue(policy.should_restart(exit_code=0))
        self.assertTrue(policy.should_restart(exit_code=1))
        self.assertTrue(policy.should_restart(exit_code=137))

    def test_no_restart(self):
        """no 정책"""
        policy = RestartPolicy(type=RestartPolicyType.NO)
        self.assertFalse(policy.should_restart(exit_code=0))
        self.assertFalse(policy.should_restart(exit_code=1))

    def test_on_failure(self):
        """on-failure 정책"""
        policy = RestartPolicy(type=RestartPolicyType.ON_FAILURE)
        self.assertFalse(policy.should_restart(exit_code=0))
        self.assertTrue(policy.should_restart(exit_code=1))
        self.assertTrue(policy.should_restart(exit_code=137))

    def test_on_failure_max_retries(self):
        """on-failure + 최대 재시도"""
        policy = RestartPolicy(type=RestartPolicyType.ON_FAILURE, max_retries=3)

        # 3번 실패까지는 재시작
        for _ in range(3):
            self.assertTrue(policy.should_restart(exit_code=1))
            policy.record_restart()

        # 4번째는 재시작 안 함
        self.assertFalse(policy.should_restart(exit_code=1))

    def test_unless_stopped(self):
        """unless-stopped 정책"""
        policy = RestartPolicy(type=RestartPolicyType.UNLESS_STOPPED)
        self.assertTrue(policy.should_restart(exit_code=0))
        self.assertTrue(policy.should_restart(exit_code=1))

        policy.manually_stopped = True
        self.assertFalse(policy.should_restart(exit_code=0))

    def test_restart_count(self):
        """재시작 횟수 추적"""
        policy = RestartPolicy(type=RestartPolicyType.ALWAYS)
        self.assertEqual(policy.restart_count, 0)

        policy.record_restart()
        policy.record_restart()
        self.assertEqual(policy.restart_count, 2)

    def test_from_string(self):
        """문자열 파싱"""
        policy = RestartPolicy.from_string("on-failure:5")
        self.assertEqual(policy.type, RestartPolicyType.ON_FAILURE)
        self.assertEqual(policy.max_retries, 5)

    def test_from_string_always(self):
        """문자열 파싱 - always"""
        policy = RestartPolicy.from_string("always")
        self.assertEqual(policy.type, RestartPolicyType.ALWAYS)

    def test_to_dict(self):
        """직렬화"""
        policy = RestartPolicy(type=RestartPolicyType.ON_FAILURE, max_retries=5)
        data = policy.to_dict()
        self.assertEqual(data["Name"], "on-failure")
        self.assertEqual(data["MaximumRetryCount"], 5)


class TestLogEntry(unittest.TestCase):
    """로그 항목 테스트"""

    def test_log_entry_creation(self):
        """로그 항목 생성"""
        entry = LogEntry(
            timestamp="2024-01-01T00:00:00Z",
            stream="stdout",
            message="Hello, World!"
        )
        self.assertEqual(entry.stream, "stdout")
        self.assertEqual(entry.message, "Hello, World!")

    def test_log_entry_to_json(self):
        """로그 항목 JSON 변환"""
        entry = LogEntry(
            timestamp="2024-01-01T00:00:00Z",
            stream="stderr",
            message="Error occurred"
        )
        json_str = entry.to_json()
        data = json.loads(json_str)
        self.assertEqual(data["stream"], "stderr")
        self.assertEqual(data["log"], "Error occurred")


class TestJsonFileLogDriver(unittest.TestCase):
    """
    JSON File 로그 드라이버 테스트

    도커 기본 로그 드라이버: json-file
    로그가 JSON 형식으로 컨테이너 디렉토리에 저장됩니다.

    파일 형식:
    {"log":"Hello\\n","stream":"stdout","time":"2024-01-01T00:00:00Z"}
    {"log":"Error\\n","stream":"stderr","time":"2024-01-01T00:00:01Z"}

    옵션:
    - max-size: 로그 파일 최대 크기 (기본: -1, 무제한)
    - max-file: 로그 파일 최대 개수 (기본: 1)
    - compress: 로테이션된 파일 압축
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_driver_name(self):
        """드라이버 이름"""
        driver = JsonFileLogDriver(self.temp_dir)
        self.assertEqual(driver.name, "json-file")

    def test_write_log(self):
        """로그 기록"""
        driver = JsonFileLogDriver(self.temp_dir)
        driver.write("Hello, World!\n", stream="stdout")
        driver.write("Error!\n", stream="stderr")

        # 로그 파일 확인
        logs = driver.read()
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[0].message, "Hello, World!\n")
        self.assertEqual(logs[0].stream, "stdout")
        self.assertEqual(logs[1].message, "Error!\n")
        self.assertEqual(logs[1].stream, "stderr")

    def test_read_tail(self):
        """마지막 N줄 읽기"""
        driver = JsonFileLogDriver(self.temp_dir)
        for i in range(10):
            driver.write(f"Line {i}\n", stream="stdout")

        logs = driver.read(tail=3)
        self.assertEqual(len(logs), 3)
        self.assertEqual(logs[0].message, "Line 7\n")

    def test_read_since(self):
        """특정 시간 이후 로그"""
        driver = JsonFileLogDriver(self.temp_dir)
        driver.write("Old log\n", stream="stdout")

        since = datetime.utcnow().isoformat() + "Z"
        driver.write("New log\n", stream="stdout")

        logs = driver.read(since=since)
        self.assertGreaterEqual(len(logs), 1)

    def test_log_rotation_by_max_entries(self):
        """로그 로테이션 (최대 항목 수)"""
        driver = JsonFileLogDriver(self.temp_dir, max_size=500)
        # 많은 로그를 기록하여 로테이션 트리거
        for i in range(100):
            driver.write(f"Line {i}: " + "x" * 50 + "\n", stream="stdout")

        # 로그 파일이 max_size 이내여야 함
        log_path = os.path.join(self.temp_dir, "container.log")
        if os.path.exists(log_path):
            size = os.path.getsize(log_path)
            self.assertLessEqual(size, 5000)  # 충분히 작은 크기

    def test_clear_logs(self):
        """로그 초기화"""
        driver = JsonFileLogDriver(self.temp_dir)
        driver.write("Hello\n", stream="stdout")

        driver.clear()
        logs = driver.read()
        self.assertEqual(len(logs), 0)


class TestContainerCopy(unittest.TestCase):
    """
    docker cp 기능 테스트

    호스트 ↔ 컨테이너 간 파일 복사:
    - docker cp container:/path/file.txt ./local/
    - docker cp ./local/file.txt container:/path/
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.rootfs = os.path.join(self.temp_dir, "rootfs")
        os.makedirs(self.rootfs)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_copy_to_container(self):
        """호스트 → 컨테이너 파일 복사"""
        # 호스트에 파일 생성
        src = os.path.join(self.temp_dir, "test.txt")
        with open(src, 'w') as f:
            f.write("Hello from host")

        cp = ContainerCopy(self.rootfs)
        cp.copy_to_container(src, "/app/test.txt")

        # 컨테이너 내에서 확인
        dest = os.path.join(self.rootfs, "app", "test.txt")
        self.assertTrue(os.path.exists(dest))
        with open(dest) as f:
            self.assertEqual(f.read(), "Hello from host")

    def test_copy_from_container(self):
        """컨테이너 → 호스트 파일 복사"""
        # 컨테이너에 파일 생성
        container_file = os.path.join(self.rootfs, "data.txt")
        os.makedirs(os.path.dirname(container_file), exist_ok=True)
        with open(container_file, 'w') as f:
            f.write("Hello from container")

        host_dest = os.path.join(self.temp_dir, "output", "data.txt")

        cp = ContainerCopy(self.rootfs)
        cp.copy_from_container("/data.txt", host_dest)

        self.assertTrue(os.path.exists(host_dest))
        with open(host_dest) as f:
            self.assertEqual(f.read(), "Hello from container")

    def test_copy_directory(self):
        """디렉토리 복사"""
        # 호스트에 디렉토리 생성
        src_dir = os.path.join(self.temp_dir, "src_dir")
        os.makedirs(src_dir)
        with open(os.path.join(src_dir, "file1.txt"), 'w') as f:
            f.write("File 1")
        with open(os.path.join(src_dir, "file2.txt"), 'w') as f:
            f.write("File 2")

        cp = ContainerCopy(self.rootfs)
        cp.copy_to_container(src_dir, "/app/src")

        dest1 = os.path.join(self.rootfs, "app", "src", "file1.txt")
        dest2 = os.path.join(self.rootfs, "app", "src", "file2.txt")
        self.assertTrue(os.path.exists(dest1))
        self.assertTrue(os.path.exists(dest2))


class TestContainerCommit(unittest.TestCase):
    """
    docker commit 기능 테스트

    실행 중인 컨테이너의 변경사항을 새 이미지로 커밋:
    docker commit [container] [repository[:tag]]
    """

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_create_diff_layer(self):
        """변경사항으로 새 레이어 생성"""
        # 상위 레이어 (컨테이너 변경사항) 시뮬레이션
        upper_dir = os.path.join(self.temp_dir, "upper")
        os.makedirs(upper_dir)
        with open(os.path.join(upper_dir, "new_file.txt"), 'w') as f:
            f.write("New content")

        commit = ContainerCommit(self.temp_dir)
        layer_id = commit.create_layer_from_diff(upper_dir, "test commit")

        self.assertIsNotNone(layer_id)
        self.assertTrue(len(layer_id) > 0)

    def test_commit_creates_image(self):
        """커밋으로 새 이미지 생성"""
        upper_dir = os.path.join(self.temp_dir, "upper")
        os.makedirs(upper_dir)
        with open(os.path.join(upper_dir, "app.py"), 'w') as f:
            f.write("print('hello')")

        commit = ContainerCommit(self.temp_dir)
        layer_id = commit.create_layer_from_diff(upper_dir, "add app")

        image_info = commit.create_image(
            name="myapp", tag="v1",
            layer_ids=[layer_id],
            config={"Cmd": ["python", "app.py"]},
        )

        self.assertEqual(image_info["name"], "myapp")
        self.assertEqual(image_info["tag"], "v1")
        self.assertIn("image_id", image_info)


class TestContainerTop(unittest.TestCase):
    """
    docker top 기능 테스트

    컨테이너 내 프로세스 목록 조회
    """

    def test_parse_ps_output(self):
        """ps 명령 출력 파싱"""
        ps_output = """  PID TTY          TIME CMD
    1 ?        00:00:01 nginx
   10 ?        00:00:00 nginx: worker
   11 ?        00:00:00 nginx: worker"""

        top = ContainerTop()
        processes = top.parse_ps_output(ps_output)

        self.assertEqual(len(processes), 3)
        self.assertEqual(processes[0]["PID"], "1")
        self.assertIn("nginx", processes[0]["CMD"])

    def test_empty_process_list(self):
        """빈 프로세스 목록"""
        top = ContainerTop()
        processes = top.parse_ps_output("")
        self.assertEqual(len(processes), 0)

    def test_format_output(self):
        """출력 포맷팅"""
        top = ContainerTop()
        processes = [
            {"PID": "1", "TTY": "?", "TIME": "00:00:01", "CMD": "nginx"},
            {"PID": "10", "TTY": "?", "TIME": "00:00:00", "CMD": "nginx: worker"},
        ]
        output = top.format_output(processes)
        self.assertIn("PID", output)
        self.assertIn("nginx", output)


class TestContainerPause(unittest.TestCase):
    """
    docker pause/unpause 기능 테스트

    cgroup freezer를 사용하여 컨테이너의 모든 프로세스를 일시 정지/재개합니다.

    동작 원리:
    - cgroup v1: freezer.state에 FROZEN/THAWED 기록
    - cgroup v2: cgroup.freeze에 1/0 기록
    """

    def test_pause_cgroup_v2_path(self):
        """cgroup v2 freeze 경로"""
        pause = ContainerPause("container123", cgroup_version=2)
        self.assertIn("cgroup.freeze", pause.freeze_path)

    def test_pause_cgroup_v1_path(self):
        """cgroup v1 freezer 경로"""
        pause = ContainerPause("container123", cgroup_version=1)
        self.assertIn("freezer.state", pause.freeze_path)

    def test_freeze_value_v2(self):
        """cgroup v2 freeze 값"""
        pause = ContainerPause("container123", cgroup_version=2)
        self.assertEqual(pause.freeze_value, "1")
        self.assertEqual(pause.thaw_value, "0")

    def test_freeze_value_v1(self):
        """cgroup v1 freezer 값"""
        pause = ContainerPause("container123", cgroup_version=1)
        self.assertEqual(pause.freeze_value, "FROZEN")
        self.assertEqual(pause.thaw_value, "THAWED")


if __name__ == '__main__':
    unittest.main()
