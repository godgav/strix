"""Local value masking for operator review. No I/O or runtime detectors."""

from __future__ import annotations

import json
import re
from urllib.parse import unquote

from strix.memory._providers import PROVIDER_PATTERNS


REDACTION_VERSION = "1"

# Every rule marks a value in the original text. Taking the union below keeps
# overlapping matches (e.g. a provider token inside a password) from exposing
# a suffix or accidentally interpreting a replacement as another secret.
type _Span = tuple[int, int, str]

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
_CONTEXT = {
    "url": r"\b[a-z][\w+.-]{0,63}://(?:[^:/@\s?#\[]*:)?(?P<value>[^/\s?#]+)@",
    "authorization": (
        r"\b(?:authorization[ \t]*:[ \t]*+(?:(?:basic|bearer|token)[ \t]++)?+|bearer[ \t]++)"
        r"""(?P<value>(?:digest|aws4-hmac-sha256) [^\r\n]+|[^'"\s<]+)"""
    ),
    "credentials": rf"\bcredentials?\s*+:?\s*[\w.@-]+\s*[:/]\s*(?P<value>{_VALUE})",
    "credential-hash": (
        r"\b(?:ntlm|nt|password|credential)\s+hash\s*[:=]\s*(?P<value>[a-f0-9]{32,})"
    ),
    "password": (
        rf"\b(?:with (?:the )?password|password (?:is|was))\s+(?P<value>{_VALUE})"
        r"|<password>(?P<xml>[^<]+)</password>"
    ),
    "twilio": r"""['"]AC[0-9a-f]{32}['"]\s*,\s*['"](?P<value>[0-9a-f]{32})['"]""",
}
_COMMAND = re.compile(
    r"""\b(curl|wget|mysql|mariadb|sshpass)\b((?:"[^"\n]*"|'[^'\n]*'|[^;\n|&"'])*)"""
)
_FLAGS = {
    "curl": r"(?:-u\s*|--user[= \t]+)",
    "wget": r"--(?:http-|ftp-)?password[= \t]+",
    "mysql": r"(?:-p|--password=)",
    "mariadb": r"(?:-p|--password=)",
    "sshpass": r"-p\s*",
}
_COOKIE = re.compile(r"(?i)\b(set-cookie|cookie)[ \t]*:[ \t]*([^\r\n]+)")
_PAIR = re.compile(r"""(?:^|;)\s*[^=;]+=(?P<value>[^;]+)""")

_FIELD = re.compile(
    r"""(?i)(?:\bdefine\(\s*['"](?P<define>\w+)['"]\s*,|"""
    r"""(?<![\w%.-])(?P<quote>['"]?)(?P<key>(?:[\w%.-]|\\u[0-9a-f]{4})+(?:\[\])?)"""
    r"""(?P=quote)[ \t]*(?P<sep>[:=]))[ \t]*"""
)
_KEYS = {
    "credential-hash": re.compile(
        r"(?:(?:password|passwd|pass|pwd|credential|ntlm|lm|nt)[_-]?hash|ntlm)$"
    ),
    "password": re.compile(r"(?:password|passwd|pswd|pwd|(?:^|[_-])pass)(?:\[\])?$"),
    "api-key": re.compile(
        r"(?:(?:api|account|access|private|secret)[_-]?key|secret[_-]?access[_-]?key)$"
    ),
    "token": re.compile(r"(?:token|csrf|session(?:id)?)$"),
    "secret": re.compile(r"(?:secret|authorization|cookie)$"),
}
_KINDS = _TOKENS.keys() | _CONTEXT.keys() | _KEYS.keys() | {"cookie"}
_MARKER = re.compile(r"\[REDACTED:(?:" + "|".join(sorted(_KINDS)) + r")\]")


def _kind(key: str) -> str | None:
    key = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), unquote(key)).lower()
    for kind, suffix in _KEYS.items():
        if suffix.search(key):
            return kind
    return None


def _field_end(text: str, start: int, sep: str | None) -> int:
    """Consume a whole quoted scalar or nested JSON value before bare text."""
    if (match := _QUOTED.match(text, start)) and (
        match.end() == len(text) or text[match.end()] in " \t\n,;)}]&"
    ):
        return match.end()
    if text[start] in "[{" and not _MARKER.match(text, start):
        try:
            _, end = json.JSONDecoder().raw_decode(text, start)
        except ValueError:
            # Unknown structured data must not fall through to a partial mask.
            return len(text)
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
    return stop.start() if stop else len(text)


def _fields(text: str) -> list[_Span]:
    spans: list[_Span] = []
    for field in _FIELD.finditer(text):
        start = field.end()
        if start == len(text) or (spans and start < spans[-1][1]):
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
        if kind != "password" and text.startswith("os.environ[", start):
            continue
        end = _field_end(text, start, field["sep"])
        if text[start] in "\"'" and text[end - 1] == text[start] and end > start + 1:
            start += 1
            end -= 1
        spans.append((start, end, kind))
    return spans


def _structural(text: str) -> list[_Span]:
    spans: list[_Span] = []
    for kind, pattern in _CONTEXT.items():
        spans.extend(
            (*match.span(match.lastgroup or "value"), kind)
            for match in re.finditer(pattern, text, re.IGNORECASE)
        )
    for header in _COOKIE.finditer(text):
        for pair in _PAIR.finditer(header[2]):
            offset = header.start(2)
            spans.append((offset + pair.start("value"), offset + pair.end("value"), "cookie"))
            if header[1].lower() == "set-cookie":
                break
    for cmd in _COMMAND.finditer(text):
        flag = _FLAGS[cmd[1]]
        for arg in re.finditer(rf"(?<!\S){flag}(?P<value>{_VALUE})", cmd[2]):
            start = cmd.start(2) + arg.start("value")
            end = cmd.start(2) + arg.end("value")
            if text[start] in "'\"":
                start += 1
                end -= 1
            if cmd[1] == "curl":
                colon = text.find(":", start, end)
                if colon < 0:
                    continue
                start = colon + 1
            spans.append((start, end, "password"))
    return spans


def redact_text(text: str) -> str:
    """Mask sensitive values before any display. Reject unsafe terminal text."""
    if any(not c.isprintable() and c not in "\n\r\t" for c in text):
        raise ValueError("Unsafe control character.")
    text = text.replace("\r\n", "\n").replace("\r", "\n").expandtabs()
    spans = _fields(text) + _structural(text)
    for kind, pattern in _TOKENS.items():
        spans.extend((m.start(), m.end(), kind) for m in re.finditer(pattern, text))
    parts: list[str] = []
    cursor = 0
    for start, end, kind in sorted(spans):
        if start >= end or _MARKER.fullmatch(text, start, end):
            continue
        if start >= cursor:
            parts.extend((text[cursor:start], f"[REDACTED:{kind}]"))
        cursor = max(cursor, end)
    parts.append(text[cursor:])
    return "".join(parts)
