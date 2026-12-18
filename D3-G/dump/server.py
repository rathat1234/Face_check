"""기존 SCP/POST 전용 대시보드 실행 명령 호환."""

from main import main

if __name__ == "__main__":
    raise SystemExit(main(legacy=True))
