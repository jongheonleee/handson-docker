"""
utils 모듈 테스트
"""
import unittest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from minidocker.utils import (
    generate_id, short_id, human_readable_size, parse_size,
    parse_image_reference, format_duration
)


class TestGenerateId(unittest.TestCase):
    """ID 생성 테스트"""

    def test_default_length(self):
        id1 = generate_id()
        self.assertEqual(len(id1), 64)

    def test_custom_length(self):
        id1 = generate_id(12)
        self.assertEqual(len(id1), 12)

    def test_uniqueness(self):
        ids = [generate_id() for _ in range(100)]
        self.assertEqual(len(set(ids)), 100)

    def test_hex_chars(self):
        id1 = generate_id()
        self.assertTrue(all(c in '0123456789abcdef' for c in id1))


class TestShortId(unittest.TestCase):
    """짧은 ID 테스트"""

    def test_short_id(self):
        full = "abc123def456ghi789jkl012mno345pqr"
        self.assertEqual(short_id(full), "abc123def456")


class TestHumanReadableSize(unittest.TestCase):
    """사이즈 포맷팅 테스트"""

    def test_bytes(self):
        self.assertEqual(human_readable_size(500), "500.0B")

    def test_kilobytes(self):
        self.assertEqual(human_readable_size(1024), "1.0KB")
        self.assertEqual(human_readable_size(1536), "1.5KB")

    def test_megabytes(self):
        self.assertEqual(human_readable_size(1024 * 1024), "1.0MB")

    def test_gigabytes(self):
        self.assertEqual(human_readable_size(1024 * 1024 * 1024), "1.0GB")


class TestParseSize(unittest.TestCase):
    """사이즈 파싱 테스트"""

    def test_bytes(self):
        self.assertEqual(parse_size('1024'), 1024)
        self.assertEqual(parse_size('1024b'), 1024)

    def test_kilobytes(self):
        self.assertEqual(parse_size('1k'), 1024)
        self.assertEqual(parse_size('1kb'), 1024)

    def test_megabytes(self):
        self.assertEqual(parse_size('1m'), 1024 * 1024)
        self.assertEqual(parse_size('1mb'), 1024 * 1024)

    def test_gigabytes(self):
        self.assertEqual(parse_size('1g'), 1024 ** 3)
        self.assertEqual(parse_size('1gb'), 1024 ** 3)


class TestParseImageReference(unittest.TestCase):
    """이미지 참조 파싱 테스트"""

    def test_simple_name(self):
        result = parse_image_reference('ubuntu')
        self.assertEqual(result['name'], 'ubuntu')
        self.assertEqual(result['tag'], 'latest')
        self.assertEqual(result['registry'], '')

    def test_name_with_tag(self):
        result = parse_image_reference('ubuntu:20.04')
        self.assertEqual(result['name'], 'ubuntu')
        self.assertEqual(result['tag'], '20.04')

    def test_with_registry(self):
        result = parse_image_reference('docker.io/library/ubuntu:20.04')
        self.assertEqual(result['registry'], 'docker.io')
        self.assertEqual(result['name'], 'library/ubuntu')
        self.assertEqual(result['tag'], '20.04')

    def test_with_digest(self):
        result = parse_image_reference('ubuntu@sha256:abc123')
        self.assertEqual(result['name'], 'ubuntu')
        self.assertEqual(result['digest'], 'sha256:abc123')


class TestFormatDuration(unittest.TestCase):
    """시간 포맷팅 테스트"""

    def test_seconds(self):
        self.assertEqual(format_duration(30), "30 seconds ago")

    def test_minutes(self):
        self.assertEqual(format_duration(120), "2 minutes ago")

    def test_hours(self):
        self.assertEqual(format_duration(7200), "2 hours ago")

    def test_days(self):
        self.assertEqual(format_duration(172800), "2 days ago")


if __name__ == '__main__':
    unittest.main()
