"""python -m semantic 명령으로 한 질문을 분석한다."""

import argparse
import json

from . import analyze


def main() -> None:
    parser = argparse.ArgumentParser(description="M005 질문 분석 미리보기")
    parser.add_argument("question", help="질문 원문")
    parser.add_argument("--profile", choices=["core", "pilot"], default="core")
    parser.add_argument("--machine", default="M005", help="세션 호기")
    args = parser.parse_args()
    try:
        result = analyze(args.question, profile=args.profile, machine=args.machine)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
