"""Safe terminal boundaries without changing saved data or result wording."""
import sys
import unicodedata
from contextlib import redirect_stderr, redirect_stdout
from functools import wraps


def visible(value: object) -> str:
    """Escape controls (including bidi controls), retaining readable Unicode."""
    def escape(char):
        if char in "\n\r\t":
            return {"\n": r"\n", "\r": r"\r", "\t": r"\t"}[char]
        n = ord(char)
        return f"\\x{n:02x}" if n <= 0xff else f"\\u{n:04x}" if n <= 0xffff else f"\\U{n:08x}"
    return "".join(escape(c) if unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} else c
                   for c in str(value))


class EncodingSafeStream:
    """Preserve stream behavior, but visibly escape unencodable output."""
    def __init__(self, stream):
        self.stream = stream

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def write(self, text):
        encoding = getattr(self.stream, "encoding", None) or "utf-8"
        self.stream.write(text.encode(encoding, errors="backslashreplace").decode(encoding))
        return len(text)


def safe_terminal_output(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with redirect_stdout(EncodingSafeStream(sys.stdout)), redirect_stderr(EncodingSafeStream(sys.stderr)):
            return function(*args, **kwargs)
    return wrapped
