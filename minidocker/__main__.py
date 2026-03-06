#!/usr/bin/env python3
"""
MiniDocker CLI 엔트리포인트

사용법:
    python -m minidocker run ubuntu /bin/bash
    python -m minidocker ps
    python -m minidocker images
"""

import sys
from .cli import main

if __name__ == '__main__':
    sys.exit(main())
