"""Local value masking for operator review. No I/O or runtime detectors."""

from __future__ import annotations

import json
import re
from enum import StrEnum, auto
from typing import NamedTuple
from urllib.parse import unquote

from strix.memory._providers import PROVIDER_PATTERNS


REDACTION_VERSION = "1"


class _Kind(StrEnum):
    AUTHORIZATION = auto()
    COOKIE = auto()
    PASSWORD = auto()


# Every rule marks a value in the original text. Taking the union below keeps
# overlapping matches (e.g. a provider token inside a password) from exposing
# a suffix or accidentally interpreting a replacement as another secret.
class _Span(NamedTuple):
    start: int
    end: int
    kind: str


_TOKENS = {
    **PROVIDER_PATTERNS,
    "jwt": r"eyJ[\w-]*\.[\w-]+\.[\w-]*",
    "private-key": (
        r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?)-----"
        r"[\s\S]*?(?:-----END \1-----|\Z)"
    ),
    "credential-hash": (
        r"\$(?:2[aby]?|argon2(?:id|i|d)|[156]|y)\$[\w./$=,+-]+"
        r"|(?i:\b[a-f0-9]{32}:[a-f0-9]{32}\b)"
    ),
}
_QUOTED = re.compile(r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""")
_VALUE = rf"""(?:{_QUOTED.pattern}|[^\s;'"&]+)"""
_ENV_VAR = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*")
_PLACEHOLDER = re.compile(
    r"^(?:\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*"
    r"|<[A-Za-z0-9_.-]+(?: [A-Za-z0-9_.-]+)*>)$"
)
_CONTEXT = {
    "url": r"\b[a-z][\w+.-]{0,63}://(?:[^:/@\s?#\[]*:)?(?P<value>[^/\s?#]+)@",
    _Kind.AUTHORIZATION: r"""\bbearer[ \t]+(?P<value><[^<>\r\n]+>|[^'"\s]+)""",
    "credentials": rf"\bcredentials?\s*+:?\s*[\w.@-]+\s*[:/]\s*(?P<value>{_VALUE})",
    "credential-hash": (
        r"\b(?:ntlm|nt|password|credential)\s+hash\s*[:=]\s*(?P<value>[a-f0-9]{32,})"
    ),
    _Kind.PASSWORD: (
        rf"\b(?:with (?:the )?password|password (?:is|was))\s+(?P<value>{_VALUE})"
        r"|<password>(?P<xml>[^<]+)</password>"
    ),
    "twilio": r"""['"]AC[0-9a-f]{32}['"]\s*,\s*['"](?P<value>[0-9a-f]{32})['"]""",
}
_AUTH_HEADER = re.compile(r"""(?i)(?P<quote>['"]?)\bauthorization[ \t]*:[ \t]*""")
_AUTH_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9._-]*[ \t]+")
_AUTH_PARAMS = re.compile(
    r"""[\w.-]+=[^=\s](?:"[^"\r\n]*"|'[^'\r\n]*'|[^,\r\n])*"""
    r"""(?:,[ \t]*[\w.-]+=[^=\s](?:"[^"\r\n]*"|'[^'\r\n]*'|[^,\r\n])*)*"""
)
_AUTH_TOKEN = re.compile(r"""<[^<>\r\n]+>|[^'"\s]+""")
_COMMAND = re.compile(
    r"""\b(curl|wget|mysql|mariadb|sshpass)\b((?:"[^"\n]*"|'[^'\n]*'|[^;\n|&"'])*)"""
)
_COMMAND_FLAGS = {
    "curl": r"(?:-u\s*|--user[= \t]+)",
    "wget": r"--(?:http-|ftp-)?password[= \t]+",
    "mysql": r"(?:-p|--password=)",
    "mariadb": r"(?:-p|--password=)",
    "sshpass": r"-p\s*",
}
_COOKIE = re.compile(r"""(?i)(?P<quote>['"]?)\b(?P<header>set-cookie|cookie)[ \t]*:[ \t]*""")
_COOKIE_PAIR = re.compile(r"""(?:^|;)\s*[^=;]+=(?P<value>[^;]+)""")

_FIELD = re.compile(
    r"""(?i)(?:\bdefine\(\s*['"](?P<define>\w+)['"]\s*,|"""
    r"""(?<![\w%.-])(?P<quote>['"]?)(?P<key>(?:[\w%.-]|\\u[0-9a-f]{4})+(?:\[\])?)"""
    r"""(?P=quote)[ \t]*(?P<sep>[:=]))[ \t]*"""
)
_KEY_SUFFIXES = {
    "credential-hash": re.compile(
        r"(?:(?:password|passwd|pass|pwd|credential|ntlm|lm|nt)[_-]?hash|ntlm)$"
    ),
    _Kind.PASSWORD: re.compile(r"(?:password|passwd|pswd|pwd|(?:^|[_-])pass)(?:\[\])?$"),
    "api-key": re.compile(
        r"(?:(?:api|account|access|private|secret)[_-]?key|secret[_-]?access[_-]?key)$"
    ),
    "token": re.compile(r"(?:token|csrf|session(?:id)?)$"),
    "secret": re.compile(r"(?:secret|authorization|cookie)$"),
}
_KINDS = _TOKENS.keys() | _CONTEXT.keys() | _KEY_SUFFIXES.keys() | {_Kind.COOKIE}
_MARKER = re.compile(r"\[REDACTED:(?:" + "|".join(sorted(_KINDS)) + r")\]")


def _kind(key: str) -> str | None:
    key = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), unquote(key)).lower()
    for kind, suffix in _KEY_SUFFIXES.items():
        if suffix.search(key):
            return kind
    return None


def _is_placeholder(value: str) -> bool:
    return bool(_PLACEHOLDER.fullmatch(value))


def _strip_quotes_span(text: str, start: int, end: int) -> tuple[int, int]:
    if end > start + 1 and text[start] in "\"'" and text[end - 1] == text[start]:
        return start + 1, end - 1
    return start, end


def _header_body_end(text: str, start: int, quote: str) -> int:
    line_end = text.find("\n", start)
    if line_end < 0:
        line_end = len(text)
    if quote:
        close = text.find(quote, start, line_end)
        if close >= 0:
            return close
    return line_end


def _field_end(text: str, start: int, sep: str | None) -> int:
    """Consume a whole quoted scalar or nested JSON value before bare text."""
    for pattern in (_QUOTED, _ENV_VAR):
        if (match := pattern.match(text, start)) and (
            match.end() == len(text) or text[match.end()] in " \t\n,;)}]&"
        ):
            return match.end()
    if text[start] in "[{" and not _MARKER.match(text, start):
        try:
            _, end = json.JSONDecoder().raw_decode(text, start)
        except ValueError:
            pass
        else:
            return end
    if sep == ":":
        # YAML scalars may include spaces, or continue in an indented block.
        if text[start] in "|>\r\n":
            block = re.compile(r"[^\n]*(?:\n[ \t]+[^\n]*)*").match(text, start)
            if block:
                return block.end()
        # A plain YAML value may contain punctuation. Only stop early for
        # a closing object or another key in an inline mapping.
        delimiters = r"""[\r\n}]|[,;]\s*['"]?[\w.-]+['"]?\s*[:=]"""
    elif text[start] in "'\"":
        delimiters = r"[\r\n&]"
    else:
        # Commas and closing parentheses are legal form and query data.
        delimiters = r"[\s&]|;\s*[\w.-]+="
    stop = re.compile(delimiters).search(text, start)
    if not stop:
        return len(text)
    return stop.end() if sep == ":" and text[start] == "{" and stop.group() == "}" else stop.start()


def _fields(text: str) -> list[_Span]:
    spans: list[_Span] = []
    for field in _FIELD.finditer(text):
        start = field.end()
        if start == len(text) or (spans and start < spans[-1].end):
            continue
        key = field["define"] or field["key"]
        kind = _kind(key)
        if not kind or (
            key.lower() in {"authorization", "cookie", "set-cookie"}
            and field["sep"] == ":"
            and not field["quote"]
        ):
            continue
        if field["quote"] and text[start] == "\n":
            while start < len(text) and text[start].isspace():
                start += 1
            if start == len(text):
                continue
        if kind != _Kind.PASSWORD and text.startswith("os.environ[", start):
            continue
        end = _field_end(text, start, field["sep"])
        start, end = _strip_quotes_span(text, start, end)
        if kind != _Kind.PASSWORD and _is_placeholder(text[start:end]):
            continue
        spans.append(_Span(start, end, kind))
    return spans


def _authorization_spans(text: str) -> list[_Span]:
    spans: list[_Span] = []
    for header in _AUTH_HEADER.finditer(text):
        body_start = header.end()
        body_end = _header_body_end(text, body_start, header["quote"])
        body = text[body_start:body_end]
        if not body:
            continue
        scheme = _AUTH_SCHEME.match(body)
        if header["quote"]:
            val_start = body_start + (scheme.end() if scheme and scheme.end() < len(body) else 0)
            val_end = body_end
            while val_end > val_start and text[val_end - 1] in " \t":
                val_end -= 1
        elif scheme and scheme.end() < len(body):
            rest_offset = scheme.end()
            rest = body[rest_offset:]
            match = _AUTH_PARAMS.match(rest) or _AUTH_TOKEN.match(rest)
            if not match:
                continue
            val_start = body_start + rest_offset
            val_end = val_start + match.end()
        else:
            match = _AUTH_TOKEN.match(body)
            if not match:
                continue
            val_start = body_start
            val_end = val_start + match.end()
        if not _is_placeholder(text[val_start:val_end]):
            spans.append(_Span(val_start, val_end, _Kind.AUTHORIZATION))
    return spans


def _context_spans(text: str) -> list[_Span]:
    spans = _authorization_spans(text)
    for kind, pattern in _CONTEXT.items():
        for match in re.finditer(pattern, text, re.IGNORECASE):
            start, end = match.span(match.lastgroup or "value")
            if kind != _Kind.PASSWORD and _is_placeholder(text[start:end]):
                continue
            spans.append(_Span(start, end, kind))
    return spans


def _cookie_spans(text: str) -> list[_Span]:
    spans: list[_Span] = []
    for header in _COOKIE.finditer(text):
        body_start = header.end()
        body_end = _header_body_end(text, body_start, header["quote"])
        body = text[body_start:body_end]
        for pair in _COOKIE_PAIR.finditer(body):
            start = body_start + pair.start("value")
            end = body_start + pair.end("value")
            if not _is_placeholder(text[start:end]):
                spans.append(_Span(start, end, _Kind.COOKIE))
            if header["header"].lower() == "set-cookie":
                break
    return spans


def _command_spans(text: str) -> list[_Span]:
    spans: list[_Span] = []
    for cmd in _COMMAND.finditer(text):
        flag = _COMMAND_FLAGS[cmd[1]]
        for arg in re.finditer(rf"(?<!\S){flag}(?P<value>{_VALUE})", cmd[2]):
            start, end = _strip_quotes_span(
                text, cmd.start(2) + arg.start("value"), cmd.start(2) + arg.end("value")
            )
            if cmd[1] == "curl":
                colon = text.find(":", start, end)
                if colon < 0:
                    continue
                start = colon + 1
            spans.append(_Span(start, end, _Kind.PASSWORD))
    return spans


def redact_text(text: str) -> str:
    """Mask sensitive values before any display. Reject unsafe terminal text."""
    if any(not c.isprintable() and c not in "\n\r\t" for c in text):
        raise ValueError("Unsafe control character.")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    spans = _fields(text) + _context_spans(text) + _cookie_spans(text) + _command_spans(text)
    for kind, pattern in _TOKENS.items():
        spans.extend(_Span(m.start(), m.end(), kind) for m in re.finditer(pattern, text))
    parts: list[str] = []
    cursor = 0
    for span in sorted(spans):
        if span.start >= span.end or _MARKER.fullmatch(text, span.start, span.end):
            continue
        if span.start >= cursor:
            parts.extend((text[cursor : span.start], f"[REDACTED:{span.kind}]"))
        cursor = max(cursor, span.end)
    parts.append(text[cursor:])
    return "".join(parts)
