"""Exercise operator review with real run files and a scripted terminal."""

from __future__ import annotations

import io
import sys
from typing import TYPE_CHECKING

import pytest

from strix.core.paths import run_dir_for
from strix.memory.redact import redact_text
from strix.memory.review import ApprovedReview, ReviewError, review_run
from strix.report.writer import write_run_record


if TYPE_CHECKING:
    from pathlib import Path


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    directory = run_dir_for("audit")
    directory.mkdir(parents=True)
    return directory


def save(run: Path, summary: str, follow_up: str = "Rotate.", /, **overrides: object) -> None:
    write_run_record(
        run,
        {
            "run_id": "audit",
            "status": "completed",
            "end_time": "2026-10-04T10:05:00+00:00",
            "targets_info": [{"original": "excluded-target"}],
            "notes": "excluded-notes",
            "scan_results": {
                "executive_summary": summary,
                "recommendations": follow_up,
                "technical_analysis": "excluded-evidence",
                "methodology": "excluded-traffic",
            },
            **overrides,
        },
    )


def review(
    monkeypatch: pytest.MonkeyPatch, actions: str = "approve\n"
) -> tuple[ApprovedReview | None, str]:
    output = Terminal()
    monkeypatch.setattr(sys, "stdin", Terminal(actions))
    monkeypatch.setattr(sys, "stdout", output)
    return review_run("Acme", "audit"), output.getvalue()


def test_completed_without_findings_or_session(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save(run, "Found password=test123", "Rotate api_key=synthetic")
    (run / "vulnerabilities.json").write_text("[]")
    original = (run / "run.json").read_bytes()
    approved, shown = review(monkeypatch)
    assert approved is not None
    assert approved.engagement == "Acme" and approved.run_id == "audit"
    assert "Acme" in shown and "audit" in shown
    assert approved.summary == "Found password=[REDACTED:password]"
    assert approved.follow_up == "Rotate api_key=[REDACTED:api-key]"
    assert approved.summary in shown and approved.follow_up in shown
    assert approved.redaction_version
    assert all(value not in shown for value in ("test123", "synthetic", "excluded-"))
    assert (run / "run.json").read_bytes() == original


@pytest.mark.parametrize(
    "status", ["running", "paused", "stopped", "budget_stopped", "interrupted", "failed"]
)
def test_incomplete(run: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    save(run, "hidden", status=status)
    with pytest.raises(ReviewError):
        review(monkeypatch)
    assert isinstance(sys.stdout, Terminal)
    assert not sys.stdout.getvalue()


@pytest.mark.parametrize("raw", [None, b"{", b"[]", b"\xff", b"{}"])
def test_unreadable(run: Path, monkeypatch: pytest.MonkeyPatch, raw: bytes | None) -> None:
    if raw is not None:
        (run / "run.json").write_bytes(raw)
    with pytest.raises(ReviewError):
        review(monkeypatch)


@pytest.mark.parametrize(
    "overrides",
    [
        {"end_time": None},
        {"end_time": "invalid"},
        {"end_time": "2026-10-04"},
        {"scan_results": {}},
        {"scan_results": None},
    ],
)
def test_bad_input(
    run: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, object]
) -> None:
    save(run, "hidden", **overrides)
    with pytest.raises(ReviewError):
        review(monkeypatch)


@pytest.mark.parametrize(
    "actions", ["", "\n", "cancel\n", "summary\nnew\n.\n", "follow-up\nnew\n.\ncancel\n"]
)
def test_cancel(run: Path, monkeypatch: pytest.MonkeyPatch, actions: str) -> None:
    save(run, "original")
    assert review(monkeypatch, actions)[0] is None


def test_edits(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save(run, "original")
    actions = (
        "summary\nEdited\npassword=forgotten\n.\nfollow-up\nRevoke token=example\n.\napprove\n"
    )
    approved, shown = review(monkeypatch, actions)
    assert approved is not None
    assert approved.summary == "Edited\npassword=[REDACTED:password]"
    assert approved.follow_up == "Revoke token=[REDACTED:token]"
    assert "Input hidden" not in shown
    assert "forgotten" not in shown and "example" not in shown
    assert shown.rindex(approved.follow_up) > shown.rindex("password=[REDACTED:password]")


def test_limits_after_masking(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    masked = " password=[REDACTED:password]"
    summary = "é" * (2000 - len(masked))
    follow_up = "y" * (1000 - len(masked))
    save(run, summary + " password=" + "a" * 100, follow_up + " password=x")
    approved, _ = review(monkeypatch)
    assert approved is not None
    assert approved.summary == summary + masked
    assert approved.follow_up == follow_up + masked
    for extra_summary, extra_follow in [("x", ""), ("", "y")]:
        save(run, summary + extra_summary + " password=x", follow_up + extra_follow + " password=x")
        assert review(monkeypatch, "approve\ncancel\n")[0] is None
        fixed, _ = review(monkeypatch, "summary\nok\n.\nfollow-up\nfix\n.\napprove\n")
        assert fixed and fixed.summary == "ok" and fixed.follow_up == "fix"


def test_tabs_preserved_and_counted_as_single_chars(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = "a\t" * 1000
    follow_up = "col1\tcol2\t" + "x" * 990
    save(run, summary, follow_up)
    approved, _ = review(monkeypatch)
    assert approved is not None
    assert approved.summary == summary
    assert approved.follow_up == follow_up


@pytest.mark.parametrize(
    ("template", "value"),
    [
        ("{}", "eyJhbGciOiJub25lIn0." + "e30."),
        ("{}", "eyJ0eXAiOiJKV1QifQ.e30." + "a" * 43),
        ("{}", "AKIA" + "EXAMPLE0" * 2),
        ("{}", "ASIA" + "B" * 16),
        ("{}", "ghp_" + "X" * 36),
        ("{}", "github_pat_" + "B" * 22 + "_" + "a" * 59),
        ("{}", "xoxb-" + "1234567890-" * 2 + "a" * 24),
        ("{}", "xoxp-" + "1234567890-" * 3 + "a" * 32),
        ("https://hooks.slack.com/services/{}", "T" * 10 + "/" + "B" * 10 + "/" + "z" * 24),
        ("{}", "rk_live_" + "A" * 24),
        ("{}", "sk_test_" + "A" * 24),
        ("{}", "SG." + "x" * 22 + "." + "a" * 43),
        ("{}", "AIza" + "X" * 35),
        ("{}", "glpat-" + "z" * 20),
        ("{}", "npm_" + "a" * 36),
        ("{}", "sk-proj-" + "B" * 60),
        ("{}", "sk-ant-api03-" + "B" * 93 + "AA"),
        ("{}", "hvs." + "x" * 24),
        ("{}", "whsec_" + "f" * 32),
        ("{}", "SK" + "a" * 32),
        ("{}", "$2b$12$" + "z" * 53),
        ("{}", "a" * 32 + ":" + "b" * 32),
        ("ntlm: {}", "c" * 32),
        ("NTLM hash: {}", "d" * 32),
        ("password_hash={}", "b" * 64),
        ("-----BEGIN RSA PRIVATE KEY-----\n{}\n-----END RSA PRIVATE KEY-----", "first\nsecond"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----\n{}", "body\nrest"),
        (r"-----BEGIN PRIVATE KEY-----\n{}\n-----END PRIVATE KEY-----", "escaped"),
        ("mysql -uroot -p{}", "notreal"),
        ("curl -s -u user:{} https://example.org", "synthetic"),
        ("sshpass -p '{}' ssh host", "with spaces"),
        ("wget --http-password={}", "synthetic"),
        ("Valid credentials: jdoe / {}", "synthetic"),
        ("default credentials admin:{}", "synthetic"),
        ("with the password {} found in backup.sql", "synthetic"),
        ("Authorization: Bearer {}", "abc.def"),
        ("Authorization: Basic {}", "YXNkOmFiYw=="),
        ("Set-Cookie: custom={}; HttpOnly", "cookievalue"),
        ("Cookie: foo=one; bar={}", "two"),
        ("mongodb+srv://user:{}@host/db", "p%40ss"),
        ("redis://:{}@db", "synthetic"),
        ("https://{}@host/", "synthetic"),
        ("X-Auth-Token: {}", "synthetic"),
        ("X-Api-Key: {}", "synthetic"),
        ("aws_secret_access_key = {}", "Az+/" * 10),
        ("SecretAccessKey={}", "Az+/" * 10),
        ("AccountKey={};EndpointSuffix=example.org", "synthetic=="),
        ("DB_PASSWORD='{}'", "a secret"),
        ("password: {}", "a secret"),
        ("?api_key={}&page=2", "synthetic"),
        ("#access_token={}", "synthetic"),
        ("user=demo&passwd={}&submit=1", "test%20data"),
        ("username=admin&password={}", "' OR 1=1--"),
        ('{{"apiKey": "{}"}}', "synthetic"),
        ('{{"password": {}}}', '{"$ne": null}'),
        ('{{"password": "{}"}}', r"abc\"def"),
        ('{{"client_secret": "{}"}}', "synthetic"),
        ("define('DB_PASSWORD', '{}')", "synthetic"),
        ("<password>{}</password>", "synthetic"),
        ("Client('AC" + "0" * 32 + "', '{}')", "a" * 32),
    ],
)
def test_secrets(run: Path, monkeypatch: pytest.MonkeyPatch, template: str, value: str) -> None:
    save(run, template.format(value))
    approved, shown = review(monkeypatch)
    assert approved is not None
    assert "[REDACTED:" in approved.summary
    assert approved.summary in shown
    assert value not in shown
    assert redact_text(approved.summary) == approved.summary


def test_controls(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    benign = "\n".join(
        [
            "password reset token expired. Password policy: minimum 6 characters.",
            "The Authorization header is missing. Check token expiry.",
            "1 UNION SELECT username, password FROM users--",
            "Traversal /../../etc/passwd HTTP/1.1",
            "sha256:" + "f" * 64,
            "commit " + "c" * 40,
            "MD5 " + "a" * 32,
            "base64 " + "YXNk" * 18,
            "pk_test_" + "a" * 32,
            "nmap -p1-65535",
            "ssh -p2222 host",
            "sqlmap -u 'https://site.test?q=1'",
            "Bearer <token>",
            "Authorization: Bearer <token>",
            "Authorization: ApiKey <api-key>",
            "Authorization: Bearer ${API_TOKEN}",
            "API_KEY=${API_KEY}",
            "API_KEY: ${API_KEY}",
            'API_KEY="${API_KEY}"',
            "token=<token>",
            "token: <your-token>",
            'API_KEY = os.environ["API_KEY"]',
            "col1\tcol2",
            "test@example.com",
            "X-Request-Id: a3bda24f-63c5-4307-b02c-a0159c52e949",
        ]
    )
    save(run, benign)
    approved, _ = review(monkeypatch)
    assert approved and approved.summary == benign


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('curl -u "admin:two words" -v', 'curl -u "admin:[REDACTED:password]" -v'),
        ('Cookie: foo="session"; bar=two', "Cookie: foo=[REDACTED:cookie]; bar=[REDACTED:cookie]"),
        (
            'curl -H "Cookie: sid=abc" https://example.com',
            'curl -H "Cookie: sid=[REDACTED:cookie]" https://example.com',
        ),
        (
            "curl -H 'Cookie: sid=abc; theme=dark' https://example.com",
            "curl -H 'Cookie: sid=[REDACTED:cookie]; theme=[REDACTED:cookie]' https://example.com",
        ),
        (
            'curl -H "Set-Cookie: id=test; Path=/; HttpOnly" https://example.com',
            'curl -H "Set-Cookie: id=[REDACTED:cookie]; Path=/; HttpOnly" https://example.com',
        ),
        (
            "Set-Cookie: id=test; Path=/; HttpOnly",
            "Set-Cookie: id=[REDACTED:cookie]; Path=/; HttpOnly",
        ),
        ("Authorization: Basic abc==", "Authorization: Basic [REDACTED:authorization]"),
        ("Authorization: ApiKey secret123", "Authorization: ApiKey [REDACTED:authorization]"),
        (
            'Authorization: OAuth oauth_token="xyz", oauth_signature="sig"',
            "Authorization: OAuth [REDACTED:authorization]",
        ),
        (
            "Authorization: NTLM TlRMTVNTUAABAAAAB4IIog==",
            "Authorization: NTLM [REDACTED:authorization]",
        ),
        ("Authorization: SSWS 00abc123def456", "Authorization: SSWS [REDACTED:authorization]"),
        (
            'Authorization: Digest username="Mufasa", realm="test", response="6629fae4"',
            "Authorization: Digest [REDACTED:authorization]",
        ),
        (
            "Authorization: AWS4-HMAC-SHA256 "
            "Credential=AKIAEXAMPLE000000000/20260101/us-east-1/s3/aws4_request, "
            "SignedHeaders=host, Signature=fe5f80f7",
            "Authorization: AWS4-HMAC-SHA256 [REDACTED:authorization]",
        ),
        (
            'curl -H "Authorization: ApiKey secret123" https://example.com',
            'curl -H "Authorization: ApiKey [REDACTED:authorization]" https://example.com',
        ),
        (
            'curl -H \'Authorization: Digest username="a", response="b"\' https://example.com',
            "curl -H 'Authorization: Digest [REDACTED:authorization]' https://example.com",
        ),
        (
            "https://u:pw@test/?password=abc&n=2",
            "https://u:[REDACTED:url]@test/?password=[REDACTED:password]&n=2",
        ),
        ("password: |\n  secret\n  tail\nname: test", "password: [REDACTED:password]\nname: test"),
        ("token: [see findings]\nNext line", "token: [REDACTED:token]\nNext line"),
        ("token: {not json}\nNext line", "token: [REDACTED:token]\nNext line"),
        ("token=[REDACTED:unknown]\nNext line", "token=[REDACTED:token]\nNext line"),
        ("password=${PASSWORD}", "password=[REDACTED:password]"),
        ("password=<password>", "password=[REDACTED:password]"),
        ("password: ${PASSWORD}\nNext line", "password: [REDACTED:password]\nNext line"),
        ('{"password":"x","mode":"debug"}', '{"password":"[REDACTED:password]","mode":"debug"}'),
        ("?%70assword=test&user=me", "?%70assword=[REDACTED:password]&user=me"),
        ("user=a&password=a,b)c&x=3", "user=a&password=[REDACTED:password]&x=3"),
        (r'{"pass\u0077ord":"x"}', r'{"pass\u0077ord":"[REDACTED:password]"}'),
        ('{"password":\n"x"}', '{"password":\n"[REDACTED:password]"}'),
        ("password: let,me,in", "password: [REDACTED:password]"),
        ("Bearer abc was exposed", "Bearer [REDACTED:authorization] was exposed"),
        ("password=[REDACTED:unknown]", "password=[REDACTED:password]"),
        ("password=[REDACTED:password]tail", "password=[REDACTED:password]"),
    ],
)
def test_value_only(run: Path, monkeypatch: pytest.MonkeyPatch, raw: str, expected: str) -> None:
    save(run, raw)
    approved, _ = review(monkeypatch)
    assert approved and approved.summary == expected


def test_inline_details(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save(
        run,
        "Summary\n~~~python\nexcluded-code\n~~~\nGET /excluded HTTP/1.1\n\nexcluded-body",
        "Fix\n## Evidence\nexcluded-details",
    )
    approved, shown = review(monkeypatch)
    assert approved and "Summary" in approved.summary and "Fix" in approved.follow_up
    assert "excluded" not in shown


@pytest.mark.parametrize("editing", [True, False])
def test_redaction_failure(run: Path, monkeypatch: pytest.MonkeyPatch, editing: bool) -> None:
    unsafe = "confidential\x1b[2J"
    save(run, "summary" if editing else "confidential", "follow" if editing else unsafe)
    with pytest.raises(ReviewError, match="Redaction failed") as error:
        review(monkeypatch, f"summary\n{unsafe}\n.\napprove\n" if editing else "approve\n")
    assert "confidential" not in str(error.value)
    assert isinstance(sys.stdout, Terminal)
    assert "confidential" not in sys.stdout.getvalue()


def test_recheck_on_approval(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save(run, "original")

    class ChangingRun(Terminal):
        def readline(self, size: int | None = -1) -> str:  # type: ignore[override]
            save(run, "resumed", status="running")
            return super().readline(-1 if size is None else size)

    monkeypatch.setattr(sys, "stdin", ChangingRun("approve\n"))
    monkeypatch.setattr(sys, "stdout", Terminal())
    with pytest.raises(ReviewError):
        review_run("Acme", "audit")


@pytest.mark.parametrize("confirm", [True, False])
def test_changed_final_check_requires_fresh_approval(
    run: Path, monkeypatch: pytest.MonkeyPatch, confirm: bool
) -> None:
    save(run, "first draft")

    def changing_check(text: str) -> str:
        return {"first draft": "first review", "first review": "final review"}.get(text, text)

    monkeypatch.setattr("strix.memory.review.redact_text", changing_check)
    approved, shown = review(monkeypatch, "approve\n" + ("approve\n" if confirm else "cancel\n"))
    assert shown.index("first review") < shown.index("final review")
    if confirm:
        assert approved and approved.summary == "final review"
    else:
        assert approved is None


def test_no_unattended_approval(run: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    save(run, "original")
    output = Terminal()
    monkeypatch.setattr(sys, "stdin", io.StringIO("approve\n"))
    monkeypatch.setattr(sys, "stdout", output)
    with pytest.raises(ReviewError, match="interactive"):
        review_run("Acme", "audit")
    assert not output.getvalue()
