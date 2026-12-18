"""기존 실행 명령과의 호환을 위한 진입점."""

from main import main

if __name__ == "__main__":
    raise SystemExit(main())
