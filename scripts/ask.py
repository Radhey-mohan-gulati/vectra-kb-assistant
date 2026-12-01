"""Ask one question from the terminal and print the JSON answer.

python -m scripts.ask "What VPN server address should I use?"
"""

import json
import sys

from app.rag import answer


def main(argv: list[str]) -> int:
    if not argv:
        print('usage: python -m scripts.ask "your question"')
        return 1
    print(json.dumps(answer(" ".join(argv)), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
