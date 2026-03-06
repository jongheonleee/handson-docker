"""
cgroups 모듈 테스트
"""
import unittest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.cgroups import parse_memory_string, parse_cpu_string


class TestParseMemoryString(unittest.TestCase):
    """메모리 문자열 파싱 테스트"""

    def test_bytes(self):
        self.assertEqual(parse_memory_string('1024'), 1024)
        self.assertEqual(parse_memory_string('1024b'), 1024)

    def test_kilobytes(self):
        self.assertEqual(parse_memory_string('1k'), 1024)
        self.assertEqual(parse_memory_string('1K'), 1024)
        self.assertEqual(parse_memory_string('512k'), 512 * 1024)

    def test_megabytes(self):
        self.assertEqual(parse_memory_string('1m'), 1024 * 1024)
        self.assertEqual(parse_memory_string('512m'), 512 * 1024 * 1024)
        self.assertEqual(parse_memory_string('512M'), 512 * 1024 * 1024)

    def test_gigabytes(self):
        self.assertEqual(parse_memory_string('1g'), 1024 * 1024 * 1024)
        self.assertEqual(parse_memory_string('2G'), 2 * 1024 * 1024 * 1024)


class TestParseCpuString(unittest.TestCase):
    """CPU 문자열 파싱 테스트"""

    def test_decimal(self):
        self.assertEqual(parse_cpu_string('0.5'), 0.5)
        self.assertEqual(parse_cpu_string('1.0'), 1.0)
        self.assertEqual(parse_cpu_string('2'), 2.0)

    def test_millicores(self):
        self.assertEqual(parse_cpu_string('500m'), 0.5)
        self.assertEqual(parse_cpu_string('1000m'), 1.0)
        self.assertEqual(parse_cpu_string('250m'), 0.25)


if __name__ == '__main__':
    unittest.main()
