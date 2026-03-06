"""
image 모듈 테스트
"""
import unittest
import sys
import os
import tempfile
import shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.image import ImageBuilder, ImageLayer, Image


class TestImageBuilder(unittest.TestCase):
    """Dockerfile 파싱 테스트"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.builder = ImageBuilder(self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_parse_dockerfile_from(self):
        """FROM 명령어 파싱"""
        content = "FROM ubuntu:20.04"
        instructions = self.builder._parse_dockerfile(content)
        self.assertEqual(instructions, [('FROM', 'ubuntu:20.04')])

    def test_parse_dockerfile_run(self):
        """RUN 명령어 파싱"""
        content = "RUN apt-get update"
        instructions = self.builder._parse_dockerfile(content)
        self.assertEqual(instructions, [('RUN', 'apt-get update')])

    def test_parse_dockerfile_env(self):
        """ENV 명령어 파싱"""
        content = "ENV PATH=/usr/local/bin:$PATH"
        instructions = self.builder._parse_dockerfile(content)
        self.assertEqual(instructions, [('ENV', 'PATH=/usr/local/bin:$PATH')])

    def test_parse_dockerfile_multiple(self):
        """여러 명령어 파싱"""
        content = """FROM ubuntu:20.04
RUN apt-get update
ENV APP_HOME=/app
WORKDIR /app
CMD ["python", "app.py"]
"""
        instructions = self.builder._parse_dockerfile(content)
        self.assertEqual(len(instructions), 5)
        self.assertEqual(instructions[0], ('FROM', 'ubuntu:20.04'))
        self.assertEqual(instructions[1], ('RUN', 'apt-get update'))
        self.assertEqual(instructions[2], ('ENV', 'APP_HOME=/app'))
        self.assertEqual(instructions[3], ('WORKDIR', '/app'))
        self.assertEqual(instructions[4], ('CMD', '["python", "app.py"]'))

    def test_parse_dockerfile_comments(self):
        """주석 무시"""
        content = """# This is a comment
FROM ubuntu
# Another comment
RUN echo hello
"""
        instructions = self.builder._parse_dockerfile(content)
        self.assertEqual(len(instructions), 2)

    def test_handle_env(self):
        """ENV 처리"""
        self.builder._handle_env("MY_VAR=my_value", "/tmp")
        self.assertIn("MY_VAR=my_value", self.builder.config.get("Env", []))

    def test_handle_workdir(self):
        """WORKDIR 처리"""
        self.builder._handle_workdir("/app", "/tmp")
        self.assertEqual(self.builder.config["WorkingDir"], "/app")

    def test_handle_expose(self):
        """EXPOSE 처리"""
        self.builder._handle_expose("80 443", "/tmp")
        self.assertIn("80/tcp", self.builder.config["ExposedPorts"])
        self.assertIn("443/tcp", self.builder.config["ExposedPorts"])

    def test_handle_cmd_json(self):
        """CMD JSON 형식 처리"""
        self.builder._handle_cmd('["python", "app.py"]', "/tmp")
        self.assertEqual(self.builder.config["Cmd"], ["python", "app.py"])

    def test_handle_cmd_shell(self):
        """CMD 쉘 형식 처리"""
        self.builder._handle_cmd('python app.py', "/tmp")
        self.assertEqual(self.builder.config["Cmd"], ["/bin/sh", "-c", "python app.py"])


class TestImageLayerID(unittest.TestCase):
    """레이어 ID 생성 테스트"""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.builder = ImageBuilder(self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_layer_id_length(self):
        """레이어 ID 길이 확인"""
        layer_id = self.builder._generate_layer_id("test content")
        self.assertEqual(len(layer_id), 64)

    def test_layer_id_hex(self):
        """레이어 ID가 16진수인지 확인"""
        layer_id = self.builder._generate_layer_id("test content")
        self.assertTrue(all(c in '0123456789abcdef' for c in layer_id))


if __name__ == '__main__':
    unittest.main()
