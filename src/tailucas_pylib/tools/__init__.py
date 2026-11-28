import sys
from typing import NoReturn


def err(msg: str, code: int = 1) -> NoReturn:
    print(msg, file=sys.stderr)
    exit(code)


def outl(msg, code=None):
    print(msg)
    if code:
        exit(int(code))


def out(msg, code=None):
    print(msg, end="")
    if code:
        exit(int(code))
