# Which secret-detection approach should redact memory records?

Research for [issue #5](https://github.com/godgav/strix/issues/5), part of the map
[issue #2](https://github.com/godgav/strix/issues/2) (memory across scans). Researched on
2026-12-05 against primary sources: PyPI metadata, upstream repositories and source, and the
installed wheels. I also ran every Python candidate on a synthetic corpus; see
[Test corpus and results](#test-corpus-and-results).

## Answer

**Use a hybrid that Strix owns: a small stdlib-only redactor in the repo. It replaces only the secret value with `[REDACTED:<kind>]`. Its rules are provider-token patterns vendored from gitleaks/betterleaks (MIT), plus structural, key-aware and narrow prose rules, with no generic entropy rule. Do not depend on `detect-secrets` or any other library.**

- **detect-secrets.** It only detects, and it covers the ticket's formats poorly. The Yelp release redacted 13/31 secrets on the main corpus and the bc fork 21/31; on a holdout they managed 9/24 and 11/24. Both missed every query string, form body, Basic header, cookie and CLI password. Bugs also leave GitHub token bodies behind, and in Yelp's release JWT signatures and private-key bodies too.
- **Its false positives and upkeep.** Its entropy plugins destroy pentest evidence: hashes, digests and base64 blobs. Its ad-hoc `scan_line` API changed 31 of 34 benign strings. Yelp's last release was in May 2024.
- **Other Python options aren't dependable yet.** secretmask has the best design (26/31 and 16/24) but is 7 weeks old with 0 stars. leakkill is a beta CLI. Presidio has no secret entities and weighs about 317 MB. LLM Guard needs torch and is stale. ggshield uploads content to a SaaS.
- **A hand-written prototype measured best.** It redacted 31/31 with 0 false positives on the corpus it was tuned on, and 19/24 with 4 false positives on the holdout. It is safe only with a fixture corpus and an idempotence test in CI.
- **Where it runs.** On the host at harvest and ingest, fail-closed, **before** the opt-in embedding call and the first LanceDB write. LanceDB keeps old versions on disk for 7 days by default.

## Context

What gets redacted: typed memory records harvested at scan end. These are finding fields from
[`UPDATABLE_REPORT_FIELDS`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L69-L99)
(`description`, `technical_analysis`, `poc_description`, `poc_script_code`, `evidence`, …), plus
coverage notes, threat models and agent notes. Secrets will be in them. The compaction prompt
tells the model to *"Copy exact values verbatim: … credentials, tokens, keys, hashes, cracked
passwords"* and to list every credential under a `## Credentials & Secrets` heading
([`strix/llm/compaction.py`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/llm/compaction.py#L95-L123)).
The sandbox image ships trufflehog and gitleaks
([`containers/Dockerfile`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/containers/Dockerfile#L182-L190)),
but harvest runs in the host Python process. Strix is Apache-2.0 and already depends on
`requests` and `pyyaml`
([`pyproject.toml`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/pyproject.toml#L6-L56)).
It resolves dependencies with a 5-day supply-chain cooldown
([`pyproject.toml`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/pyproject.toml#L76-L80)).

## Comparison table

Coverage is the number of secrets fully redacted with the random-shaped (R) values. The main
corpus has 31 secrets and 34 benign strings; the holdout has 24 secrets and 20 benign strings.
"FP" counts benign strings the tool changed. See [the method](#method).

| Option (version) | What it is | Redacts in place? | Coverage main / holdout | Benign FP main / holdout | Maintenance (latest release) | License | Runtime deps / weight | Verdict |
|---|---|---|---|---|---|---|---|---|
| **Hand-written regex set** (prototype written for this research, v2) | ~35 regexes, stdlib `re` | Yes, span-based, value only, `[REDACTED:<kind>]` | **31/31** (tuned on it) / **19/24** | **0/34** (v1: 3) / 4/20 | Ours to maintain | Strix's own (Apache-2.0); vendored rules MIT | None | **Recommended**, as a hybrid with vendored provider rules |
| [Yelp `detect-secrets`](https://pypi.org/project/detect-secrets/) 1.5.0, `scan_file`, all 27 plugins | Plugin scanner for repositories | No. Detection only; caller must replace values | 13/31 / 9/24 | 6/34 / 2/20 | **Dormant**: last release [2024-05-06](https://github.com/Yelp/detect-secrets/blob/master/CHANGELOG.md); last code commit 2025-01-06, then one CI-only commit in April 2026 ([commits](https://github.com/Yelp/detect-secrets/commits/master)) | Apache-2.0 | `pyyaml`, `requests`, both already in Strix ([PyPI](https://pypi.org/project/detect-secrets/)) | Reject |
| same, entropy plugins off | | No | 10/31 / 7/24 | 0/34 / 0/20 | | | | Reject |
| same, ad-hoc `scan_line` API | | No | 31/31 | **31/34** | | | | Unusable (see [failure 1](#failure-modes-found-in-detect-secrets)) |
| [`bc-detect-secrets`](https://pypi.org/project/bc-detect-secrets/) 1.5.55 (Bridgecrew/Prisma fork), `scan_file`, all 22 plugins | Fork of the above | No. Detection only | 21/31 / 11/24 | 6/34 / 2/20 | Active: 9 releases in 2026, latest 2026-11-25 ([commits](https://github.com/bridgecrewio/detect-secrets/commits/master)) | Apache-2.0 | adds `unidiff` | Reject |
| same, entropy plugins off | | No | 18/31 / 9/24 | 0/34 / 0/20 | | | | Reject |
| [`secretmask`](https://pypi.org/project/secretmask/) 1.0.0 | Zero-dependency masker for strings and nested data | Yes (`mask_text`, `mask`, `mask_json`; full/label/partial/HMAC strategies) | 26/31 / 16/24 | 5/34 (4 with email off) / 1/20 | **New**: first upload 2026-10-14; 11 commits, 0 stars ([repo](https://github.com/JaviLianes8/secretmask)) | MIT | None | Don't depend on it; borrow its design |
| [`leakkill`](https://pypi.org/project/leakkill/) 0.8.2 | Repo/agent secret scanner with 214 gitleaks rules ported to Python | No. Library returns values; its CLI masks for display | 19/31 / 11/24 | 0/34 / 0/20 | Beta, first upload 2026-10-01; 61 commits, 1 star ([repo](https://github.com/ayushanand27/leakkill)) | MIT | None | Reject. Gitleaks allowlists skip fake test values (F mode: 12/31) |
| [Presidio](https://github.com/data-privacy-stack/presidio) 2.2.366 (analyzer + anonymizer) | PII detection and anonymization | Yes (anonymizer operators) | Not run: no secret entities built in ([supported entities](https://github.com/data-privacy-stack/presidio/blob/main/docs/supported_entities.md)) | Not run | Active, 2026-10-27; moved from Microsoft to community governance ([transition](https://github.com/data-privacy-stack/presidio/blob/main/docs/project_transition.md)) | MIT | 55 packages, 317 MB without a spaCy model; default engine downloads `en_core_web_lg` at run time | Reject. We would write every regex ourselves anyway |
| [LLM Guard](https://pypi.org/project/llm-guard/) 0.3.16, `Secrets` scanner | LLM I/O guardrails; the secrets scanner wraps bc-detect-secrets | Yes, find-and-replace of the first occurrence ([source](https://github.com/protectai/llm-guard/blob/main/llm_guard/input_scanners/secrets.py)) | Not run | Not run | Last release 2025-05-19 | MIT | `torch`, `transformers`, pins presidio and bc-detect-secrets ([PyPI](https://pypi.org/project/llm-guard/)) | Reject (weight, staleness) |
| [ggshield](https://pypi.org/project/ggshield/) 1.57.0 | GitGuardian CLI | No | Not run | Not run | Active, 2026-11-24 | MIT | 26 direct requirements; **sends content to the GitGuardian API and needs an account** ([README](https://github.com/GitGuardian/ggshield)) | Reject. Confidential client data must not leave the host |
| gitleaks / [betterleaks](https://github.com/betterleaks/betterleaks) / [trufflehog](https://github.com/trufflesecurity/trufflehog) | Go binaries | betterleaks has `redact`; others detect only | Not run (not Python) | | gitleaks: latest release v8.30.1; commits from June to October 2026 are dependency bumps only ([commits](https://github.com/gitleaks/gitleaks/commits/master)). betterleaks: same author, per both LICENSE files | MIT / MIT / **AGPL-3.0** | Native binary on the host | Use gitleaks/betterleaks **rules** as a source to vendor; never copy trufflehog code (AGPL) |

## Test corpus and results

### Method

- **Environment.** Each candidate was installed in its own Python 3.12 venv with `uv`, outside
  the repo: `detect-secrets==1.5.0`, `bc-detect-secrets==1.5.55`, `secretmask==1.0.0`,
  `leakkill==0.8.2`, and `presidio-analyzer`/`presidio-anonymizer==2.2.366`. The prototype ran
  on Python 3.13.
- **No real secrets anywhere.** Secret values are built at run time in two modes:
  - **F (fake-literal):** obviously fake fillers, for example `AKIAEXAMPLEEXAMPLE00` or a JWT
    whose payload decodes to `{"sub":"fake-user-0000",...,"note":"EXAMPLE ONLY"}`.
  - **R (random-shaped):** the same templates, with the variable part drawn from
    `random.Random(1337)` in the provider's alphabet and length. These values exist only in
    memory during the run. This document lists their templates, never their values.
- **Turning detectors into redactors.** For tools that only detect, I replaced every reported
  `secret_value` with a marker, the way LLM Guard does
  ([source](https://github.com/protectai/llm-guard/blob/main/llm_guard/input_scanners/secrets.py)).
  For detect-secrets I used `scan_file` on a fresh temp file per record, LLM Guard's approach. I
  also ran the documented ad-hoc `scan_line` per line.
- **Scoring for secrets.** Each secret case lists the substrings that must disappear (the
  value, not the key name).
  - **R**: all of them removed.
  - **P**: some removed.
  - **D**: the text changed, but the secret survived (for example, only the PEM header was
    replaced).
  - **M**: the text was left unchanged.
- **Scoring for benign strings.** A benign string must come back byte-for-byte unchanged;
  otherwise it counts as **FP**.
- **Borderline items** are reported but not scored.
- **Holdout.** I froze the prototype at v2 and then wrote a second, holdout corpus of 44 items
  with new syntaxes, to measure overfitting.

### Corpus (main, 70 items)

Secrets (S01–S31). The shapes are templates; `n×[set]` means n characters from that set.

| id | case | shape |
|---|---|---|
| S01/S02 | JWT in prose / in `Authorization: Bearer` | `eyJ…` header `.` b64url JSON payload `.` 32-byte or 43×[b64url] signature |
| S03 | AWS access key id | `aws_access_key_id = ` `AKIA`+16×[A-Z0-9] (F: `AKIAEXAMPLEEXAMPLE00`) |
| S04/S05 | AWS secret key, ini / inside an env dump line | 40×[A-Za-z0-9+/] |
| S06/S07 | GitHub classic / fine-grained PAT | `ghp_`+36×[alnum]; `github_pat_`+22+`_`+59 |
| S08/S09 | Slack bot token / webhook URL | `xoxb-`digits`-`digits`-`24×[alnum]; `hooks.slack.com/services/T…/B…/`24×[alnum] |
| S10 | Stripe live secret key | `sk_` `live_`+24×[alnum] |
| S11/S12 | PEM RSA / OpenSSH private key block | multi-line BEGIN/body/END |
| S13/S14 | `user:pass@` in a postgres / https URL | `scheme://user:PASS@host` |
| S15 | JSON password, weak human value | `{"username": "admin", "password": "Winter2026!"}` |
| S16/S17 | JSON `access_token` / hex `apiKey` | 32×[alnum] / 32×[hex] |
| S18/S19/S20 | query `api_key=` / query `password=` / form body `password=` | |
| S21/S22 | `Authorization: Basic` / `Cookie: sessionid=` | |
| S23/S24 | `curl -u admin:PASS` / `mysql -pPASS` | |
| S25/S26 | prose: "…with the password PASS found in backup.sql" / note: "Valid credentials: jdoe / PASS" | |
| S27 | PoC script: `json={"password": …}`, `headers={"X-Api-Key": …}` | two values |
| S28/S29/S30/S31 | `.env DB_PASSWORD=` / unquoted YAML `password:` / `X-API-Key:` header / Google `AIza`+35 | |

Benign pentest strings (B01–B34), stored verbatim in the harness:

- **SQLi:**
  - `' OR '1'='1' -- -`
  - `1 UNION SELECT username, password FROM users--`
  - `username=admin&password=' OR 1=1--`
- **XSS:**
  - `<script>alert(document.cookie)</script>`
  - `"><img src=x onerror=alert(1)>`
- **SSTI:**
  - `{{config.__class__.__init__.__globals__['os'].popen('id').read()}}`
  - `${7*7} #{7*7} <%= 7*7 %> {{7*7}}`
- **Traversal:** `../../../../etc/passwd`
- **Command injection:** `; cat /etc/shadow`
- **Hashes:** MD5, SHA-1 commit id, SHA-256, `nginx@sha256:` digest
- **UUIDs:** in an IDOR path and in `X-Request-Id`
- **base64:**
  - a JSON cookie
  - a Java serialized `rO0AB…` object
  - 48 random bytes
  - `PHNjcmlwdD5…` (an encoded XSS payload)
  - an SRI `sha384-…` hash
- **Encoded payloads:** hex-encoded, URL-encoded
- **Other strings:**
  - a plain URL with a query
  - an AWS ARN
  - an email and an IP
  - prose with secret words ("password reset token…", "Password policy: minimum 6 characters")
  - PoC `{"username": "admin'--", "password": "x"}`
  - a hashcat command
  - a server banner
  - a MongoDB ObjectId
  - placeholders `Bearer <token>`, `password=${DB_PASSWORD}`, `API_KEY = os.environ["API_KEY"]`

Borderline (X01–X05), a policy call:
- a forged `alg=none` JWT (an attacker payload)
- a bcrypt `password_hash=` from a DB dump
- the well-known empty-password NTLM pair
- a CSRF token in a form body
- a Stripe *publishable* `pk_test_` key (public by design)

### Results, main corpus (R mode)

`proto-v1` is the prototype's first, untuned run; `proto` is v2. Column codes:
- `yelp-line`: Yelp `scan_line`
- `yelp-file`: Yelp `scan_file`
- `-noent`: entropy plugins off
- `bc-*`: bc-detect-secrets
- `sm-noemail`: secretmask without its email rule

| id | case | proto-v1 | proto | yelp-line | yelp-file | yelp-noent | bc-file | bc-noent | secretmask | sm-noemail | leakkill |
|---|---|---|---|---|---|---|---|---|---|---|---|
| S01 | JWT in prose | R | R | R | P | P | R | R | R | R | R |
| S02 | JWT in Authorization: Bearer | R | R | R | P | P | R | R | R | R | R |
| S03 | AWS access key id | R | R | R | R | R | R | R | R | R | R |
| S04 | AWS secret key (ini) | R | R | R | R | R | R | R | R | R | R |
| S05 | AWS secret key (env dump) | R | R | R | M | M | R | R | R | R | R |
| S06 | GitHub classic PAT | R | R | R | D | D | R | D | R | R | R |
| S07 | GitHub fine-grained PAT | R | R | R | R | M | R | M | R | R | R |
| S08 | Slack bot token | R | R | R | R | R | R | R | R | R | R |
| S09 | Slack webhook URL | R | R | R | R | R | R | R | R | R | R |
| S10 | Stripe live secret key | R | R | R | R | R | R | R | R | R | R |
| S11 | PEM RSA private key block | R | R | R | D | D | R | R | R | R | D |
| S12 | OpenSSH private key block | R | R | R | D | D | R | R | R | R | D |
| S13 | user:pass@ DB URL | R | R | R | R | R | R | R | R | R | M |
| S14 | user:pass@ HTTP URL | R | R | R | R | R | R | R | R | R | M |
| S15 | JSON password (weak, human) | R | R | R | R | R | R | R | R | R | M |
| S16 | JSON access_token | R | R | R | R | M | R | R | R | R | R |
| S17 | JSON apiKey (hex) | R | R | R | R | R | R | R | R | R | R |
| S18 | query string api_key | R | R | R | M | M | M | M | R | R | M |
| S19 | query string password | R | R | R | M | M | M | M | R | R | R |
| S20 | form body password | R | R | R | M | M | M | M | R | R | M |
| S21 | HTTP Basic header | R | R | R | M | M | M | M | R | R | R |
| S22 | session cookie | R | R | R | M | M | M | M | D | D | M |
| S23 | curl -u user:pass | R | R | R | M | M | M | M | M | M | R |
| S24 | mysql -p&lt;password&gt; | R | R | R | M | M | M | M | M | M | M |
| S25 | credential in prose | R | R | R | M | M | M | M | M | M | M |
| S26 | user / pass in agent note | R | R | R | M | M | M | M | D | D | M |
| S27 | PoC script: password + X-Api-Key | R | R | R | P | P | R | R | R | R | P |
| S28 | .env DB_PASSWORD | R | R | R | R | R | R | R | R | R | R |
| S29 | YAML password (unquoted) | R | R | R | M | M | M | M | R | R | R |
| S30 | X-API-Key header | R | R | R | M | M | R | R | R | R | R |
| S31 | Google API key | R | R | R | R | M | R | M | R | R | R |
| | **secrets fully redacted (R mode)** | **31** | **31** | 31 | 13 | 10 | 21 | 18 | 26 | 26 | 19 |
| | **secrets fully redacted (F mode)** | 31 | 31 | 31 | 10 | 10 | 18 | 18 | 26 | 26 | **12** |
| | **benign strings changed (of 34)** | 3 | **0** | **31** | 6 | 0 | 6 | 0 | 5 | 4 | 0 |
| X01 | forged alg=none JWT | red. | kept | red. | red. | red. | red. | red. | red. | red. | red. |
| X02 | bcrypt hash from a DB dump | kept | kept | red. | kept | kept | kept | kept | red. | red. | kept |
| X03 | empty-password NTLM pair | kept | kept | red. | kept | kept | kept | kept | kept | kept | kept |
| X04 | CSRF token in form body | red. | red. | red. | kept | kept | red. | red. | red. | red. | kept |
| X05 | Stripe publishable key | kept | kept | red. | kept | kept | kept | kept | kept | kept | kept |

Which benign strings each tool changed (the same in both modes):

- **yelp-file:**
  - MD5 (B10)
  - SHA-256 (B12)
  - Java serialized base64 (B17)
  - random base64 blob (B18)
  - base64 XSS payload (B19)
  - SRI hash (B20)
- **bc-file:** B10, B12, the image digest (B13), B17, B18, B19.
- **Both, with entropy plugins off:** none.
- **secretmask:**
  - SQLi payload in a password field (B03)
  - the email (B25)
  - PoC `"password": "x"` (B28)
  - `password=${DB_PASSWORD}` (B33)
  - `os.environ["API_KEY"]` (B34)
- **proto-v1:**
  - `/etc/passwd HTTP/1.1`, where the prose rule took `HTTP/1.1` as a password (B08)
  - B33
  - B34
- **yelp-line:** everything except B01, B07 and B34.

Timing per 70 records (not a decision factor):
- prototype and secretmask: about 5 ms
- detect-secrets `scan_file`: about 80–140 ms, mostly temp-file I/O
- leakkill: about 80–120 ms

### Results, holdout corpus (R mode, written after freezing prototype v2)

Holdout secrets:
- a JWT `id_token` in JSON
- AWS IMDS credentials returned through SSRF: `ASIA…`, the secret key and a session token
- `gho_` in a git remote URL
- `xoxp-` in JS
- a Stripe `rk_` key
- a PEM inside a JSON string with `\n` escapes (service-account file)
- `redis://:PASS@`
- `mongodb+srv://`
- Python `password=` kwarg
- PHP `define('DB_PASSWORD', …)`
- XML `<password>`
- `Set-Cookie`
- `#access_token=` in a URL fragment
- form `passwd=`
- JSON `client_secret`
- `wget --http-password=`
- `sshpass -p '…'`
- "default credentials admin:PASS"
- `X-Auth-Token:`
- Azure `AccountKey=`
- `.npmrc _authToken=npm_…`
- `VAULT_TOKEN=hvs.…`
- SendGrid `SG.…`
- a Twilio auth token as a positional argument

Holdout benign strings:
- Log4Shell
- XXE
- NoSQL `{"password": {"$ne": null}}`
- SSRF to IMDS
- prototype pollution
- GraphQL introspection
- JWT `kid` traversal
- SHA-512
- a base64 gzip blob
- short commit ids
- a subscription UUID
- prose that mentions tokens, passwords and the Authorization header
- a CSP nonce
- `nmap -p1-65535`
- `ssh -p2222`
- `sqlmap -u 'https://…'`

| | proto | yelp-file | yelp-noent | bc-file | bc-noent | secretmask | leakkill |
|---|---|---|---|---|---|---|---|
| secrets fully redacted, R (of 24) | **19** | 9 | 7 | 11 | 9 | 16 | 11 |
| secrets fully redacted, F (of 24) | **19** | 7 | 7 | 8 | 8 | 16 | 7 |
| benign strings changed (of 20) | 4 | 2 | 0 | 2 | 0 | 1 | 0 |

- **Prototype misses:**
  - PHP `define()`
  - XML `<password>`
  - `sshpass -p '…'`
  - Azure `AccountKey`
  - the Twilio positional token
- **Prototype false positives:**
  - NoSQL `{"$ne": null}` under `password`
  - `nmap -p1-65535` and `ssh -p2222`, because a `-p` rule written for `mysql` fired on them
  - `sqlmap -u 'https://…'`, because a `-u user:pass` rule written for `curl` fired on it
- **secretmask:**
  - missed XML, PHP, `Set-Cookie`, `sshpass`, the prose `admin:PASS`, Azure, SendGrid and
    Twilio
  - false positive: the NoSQL payload
- **detect-secrets:** both variants missed every URL-userinfo variant except mongodb, and every
  query, form, cookie and CLI case. With entropy on, they redacted the SHA-512 and the gzip
  blob.
- **Missed by every tool:** PHP `define()`, XML `<password>`, `sshpass` and the Twilio
  positional token.

### Failure modes found in detect-secrets

Each was verified by running the code and reading the installed source.

1. **The ad-hoc API does not apply the entropy limit.** `scan_line` runs plugins with
   `enable_eager_search=True`. With eager search on, `HighEntropyStringsPlugin.analyze_line`
   returns every unquoted token and leaves the limit check to the display layer ("we perform the
   limit filtering outside this function")
   ([`high_entropy_strings.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/high_entropy_strings.py)).
   Example: on `password = "Winter2026!"` it reported `password` and `Winter2026` as
   "Base64 High Entropy String". Result: 31/34 benign strings changed. A correct integration
   must use `scan_file`, which needs a temp file containing confidential text (LLM Guard does
   this), or call plugin internals.
2. **GitHub tokens: only the prefix is reported.** `RegexBasedDetector.analyze_string` yields
   capture groups when a regex has any
   ([`base.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/base.py)).
   `GitHubTokenDetector` uses `(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{36}`
   ([`github_token.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/github_token.py)),
   so the reported "secret" is `ghp`. Replacing it leaves the token body (cells marked D). The
   bc fork has the same file. In R mode its entropy plugin happens to catch the body.
3. **Yelp's JWT regex is lazy.** `eyJ…\.?[A-Za-z0-9-_.+/=]*?` matches without the signature, so
   the signature survives (cells marked P).
   ([`jwt.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/jwt.py)).
   bc changed the regex to greedy `*`.
4. **Private keys: Yelp reports only the header.** It reports `BEGIN RSA PRIVATE KEY`, so the
   key body survives (cells marked D)
   ([`private_key.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/private_key.py)).
   bc reports the block, but its detector re-reads the file and caches state per file name
   (`_analyzed_files`, `_sized_files`)
   ([bc `private_key.py`](https://github.com/bridgecrewio/detect-secrets/blob/master/detect_secrets/plugins/private_key.py)).
   My first harness reused one temp file name, and bc then found no keys after the first
   record. I fixed the harness to use a fresh name per call.
5. **Configuration is process-global.** `get_settings()` is an `lru_cache(maxsize=1)`
   singleton, and `transient_settings` mutates it
   ([`settings.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/settings.py)).
   That is unsafe if two harvests or recalls ever run concurrently.
6. **Known gaps, by design.** The README lists "Multi-line secrets" and
   "default passwords that don't trigger the `KeywordDetector` (e.g. `login = "hunter2"`)" as
   not prevented ([README](https://github.com/Yelp/detect-secrets/blob/master/README.md)).
   bc-detect-secrets 1.5.55 ships 22 plugins against Yelp 1.5.0's 27: it lacks GitLab, OpenAI,
   PyPI, Telegram and IPPublic (verified by listing the installed packages).

Gitleaks-derived filters skip fake values. leakkill redacted 19/31 in R mode but 12/31 in F
mode. Its port of the gitleaks rules keeps three kinds of filter:
- per-rule entropy thresholds (130 of the 222 gitleaks rules have one)
- allowlists, for example `.+EXAMPLE$` on `aws-access-token`
  ([`gitleaks.toml`](https://github.com/gitleaks/gitleaks/blob/master/config/gitleaks.toml))
- its own filters for test names, placeholders and entropy below 3.5
  ([repo](https://github.com/ayushanand27/leakkill), `scanner.py` in the 0.8.2 wheel)

That behavior is right for repository scanning and wrong for a redactor. It is also a trap for
Strix's own tests: a fixture with an `EXAMPLE` value could pass while real keys leak.

### Demo: prototype v2 on a realistic finding record

Input:

```text
Confirmed SQLi on POST /api/login (parameter `username`): ' OR '1'='1' -- -
Dumped row: {"id": "3f6c1a52-8d4e-4b7a-9c21-5e0f7d9a2b13", "username": "admin", "password": "Winter2026!"}
Reused the session: Cookie: sessionid=fakesession0fakesession0fakesess
Config leak: DATABASE_URL=postgres://app_user:FakePassw0rd-x@db.internal.example:5432/prod
Web shell md5 ef22d40c7ec5a9e96a52b1b6ce315c59 uploaded to /uploads/x.php
```

Prototype v2 output (verbatim):

```text
Confirmed SQLi on POST /api/login (parameter `username`): ' OR '1'='1' -- -
Dumped row: {"id": "3f6c1a52-8d4e-4b7a-9c21-5e0f7d9a2b13", "username": "admin", "password": "[REDACTED:password]"}
Reused the session: [REDACTED:session] sessionid=[REDACTED:session]
Config leak: DATABASE_URL=postgres://app_user:[REDACTED:url_password]@db.internal.example:5432/prod
Web shell md5 ef22d40c7ec5a9e96a52b1b6ce315c59 uploaded to /uploads/x.php
```

What the output shows:
- The payload, UUID, MD5, user name and host survive, and the values are gone.
- The demo also exposed two prototype bugs that neither corpus caught:
  - In the prose "session: Cookie:", the key=value rule redacted the word `Cookie:`.
  - A second pass is **not idempotent**: the unquoted value class stops at `]`, so markers get
    re-wrapped.
- secretmask on the same input left the cookie untouched; its text mode has no cookie rule.

### What was verified by running code, and what was read

- **Verified by running:**
  - every coverage, FP and timing number above
  - failure modes 1–4
  - the plugin counts
  - Presidio's runtime model download: `AnalyzerEngine()` failed after
    `spacy_nlp_engine.py` called `spacy.cli.download("en_core_web_lg")`
  - Presidio's venv size: 55 packages, 317 MB, without a model
  - that 196 of 221 gitleaks v8 rules compile unchanged in Python `re` (481 of 503 for
    betterleaks)
  - the prototype demo
- **Read, not run:**
  - maintenance dates, licenses and dependency lists (PyPI JSON and GitHub pages)
  - LLM Guard's redaction code
  - ggshield's API requirement
  - LanceDB's retention docstring
  - the betterleaks launch, which is from secondary press:
    [Help Net Security](https://www.helpnetsecurity.com/2026/03/19/betterleaks-open-source-secrets-scanner/)

## Recommended design

### Library vs regex vs hybrid: hybrid, owned in the repo, stdlib only

A new module, for example `strix/memory/redact.py`, would be pure functions with no I/O and no
global state:

- `redact_text(text) -> Redacted(text, hits)`, where each hit carries a kind and a span, never
  the value.
- `redact_record(record)`, which walks the dicts and lists of a typed record. Under a sensitive
  key (`password`, `*_token`, `client_secret`, `authorization`, `cookie`, …) it replaces the
  whole value. Every other string goes through `redact_text`.

Rule layers, applied in order; the first match wins on overlap:

1. **Provider tokens.** A curated set of 25–40 high-confidence, prefix-anchored rules: AWS
   `AKIA|ASIA|ABIA|ACCA`, GitHub `gh[pousr]_` and `github_pat_`, GitLab, Slack `xox*`/`xapp`
   and webhooks, Stripe `sk|rk|whsec`, Google `AIza`, OpenAI/Anthropic, npm, SendGrid, Vault
   `hvs.`, Azure `AccountKey=`, JWTs (only signed ones), and PEM/OpenSSH/PGP private-key blocks
   (header and footer kept, body removed, unterminated blocks handled).
   - Port them from [gitleaks](https://github.com/gitleaks/gitleaks/blob/master/config/gitleaks.toml)
     or [betterleaks](https://github.com/betterleaks/betterleaks/blob/main/config/betterleaks.toml),
     both MIT, with the license notice. 196 of the 221 gitleaks rules compile in Python as-is.
   - The failures are Go-isms: mid-pattern `(?i)` ("global flags not at the start") and `\z`.
     One rule uses POSIX `[[:alnum:]]`, which Python reads differently without erroring. Each
     vendored rule therefore needs a fixture test.
   - Drop the upstream allowlists that skip `EXAMPLE` and `test` values.
2. **Structural credentials**, where position makes a value secret:
   - URL userinfo `scheme://user:PASS@`, including an empty user
   - `Authorization` and `Proxy-Authorization` with any scheme, and bare `Bearer`
   - `Cookie` and `Set-Cookie` values
   - **command-aware** CLI flags: `curl -u/--user`, `wget --http-password`, `mysql -p…`,
     `sshpass -p`, `--password=`. The `-p` and `-u` rules must be scoped to the command; the
     holdout showed they otherwise hit `nmap`, `ssh` and `sqlmap`.
3. **Key/value with a sensitive key name** in JSON, Python kwargs, YAML, `.env`/ini, query
   strings, URL fragments, form bodies, XML elements and PHP `define()`. The key must *end* in
   the secret word (secretmask's `KeyMatcher` approach), so `passwordless` and `tokenizer`
   don't match. Skip `${VAR}`, `<placeholder>`, `{{tmpl}}` and code references like
   `os.environ[…]`.
4. **Narrow prose rules** for agent notes: "password is X", "with the password X",
   "credentials user:pass", "user / pass". A value must contain a digit or symbol unless it is
   quoted.
5. **No generic entropy rule.** Every entropy-based run here traded hashes, digests and base64
   evidence for a few extra hits. Add a key-scoped entropy check only if fixtures show a need.

Borrow from secretmask's design without depending on it:
- bounded, linear-time patterns with the run limits in its comments
- a word-boundary key matcher
- an explicit idempotence guarantee

### Redaction marker format

`[REDACTED:<kind>]`, for example `[REDACTED:password]`, `[REDACTED:jwt]`,
`[REDACTED:aws_access_key_id]`, `[REDACTED:private_key]`, `[REDACTED:url_password]`,
`[REDACTED:session]`.

- **Replace only the value.** Keep the key name, user name, host, scheme, header name and
  PEM armor. The record then still says *"a working admin password for db.internal was found
  in backup.sql"*, which is what recall needs.
- **ASCII and bracketed.** It survives JSON, Markdown and SARIF, and the BM25 tokenizer sees
  `redacted` plus the kind.
- **A small fixed vocabulary of kinds**, so recall can filter on them.
- **Idempotent.** A rule must never match inside a marker. Test this as a property:
  `redact(redact(x)) == redact(x)`. The prototype failed it, as shown in the demo.
- **No fingerprint in v1.** A plain hash of a weak password can be reversed by guessing.
  secretmask's docs make the same point for its `HASH` strategy. If cross-record correlation is
  wanted later ("same credential reused on two hosts"), add `HMAC-SHA256(engagement_key,
  value)[:8]`, with the key stored outside the memory store.

### Where in the pipeline it runs

```text
run artifacts (vulnerabilities.json, .state/{coverage,threat_models,notes}.json)
  -> harvest: build typed records                 (host, in-process)
  -> redact_record()   <- the only path into memory; fail closed
  -> [opt-in] LiteLLM embedding                   (text leaves the host here)
  -> MemoryBackend.write() -> LanceDB             (versions kept on disk)
recall: MemoryBackend.search() -> redact_text() again -> prompt context
```

- **Inside the harvest/ingest layer, not the backend.** The same function serves scan-end
  harvest and `strix memory ingest` backfill, and swapping the `MemoryBackend` cannot skip it.
  Records gain a `redaction_version` field, so a later rule update can re-redact old rows.
- **Before embedding.** Opt-in embeddings send record text to a third-party provider.
- **Before the first LanceDB write.** LanceDB `optimize()` removes old versions only when they
  are older than `cleanup_older_than`, which defaults to **7 days**
  ([`lancedb/table.py`, `optimize` docstring](https://github.com/lancedb/lancedb/blob/main/python/python/lancedb/table.py)).
  A secret written once and "fixed" by an update stays on disk for at least that long. The same
  applies to `strix memory purge`: it must prune versions explicitly.
- **Again at recall**, before injecting into a prompt. It is cheap, and it covers rows written
  by older rule versions.
- **Fail closed.** If redaction raises, drop the record and count it in the harvest summary;
  never store it raw. Cap the size of each field, as a guard against regex backtracking cost on
  huge evidence blobs.
- **On the host, never by shelling out** to the sandbox's trufflehog or gitleaks. The harvest
  runs after the sandbox may be gone, and a subprocess per record is slow and fragile.
- **Tests.** Parametrized fixtures, with "must redact" and "must keep" lists. Use this corpus
  and holdout as the seed. Build secret values at run time from templates, so neither GitHub
  push protection nor CI secret scanners trip on them, and so upstream `EXAMPLE` allowlists
  can't mask a regression. Add the idempotence property test.

## Risks

1. **Recall is never 100%.**
   - Every candidate, the prototype included, missed holdout formats: PHP `define()`, XML, a
     Twilio positional token.
   - Treat redaction as one layer, not a guarantee. Keep the rest of the settled design: opt-in,
     engagement isolation enforced in code, and `purge`.
   - Write the store with owner-only permissions, like Strix's existing
     [`write_secret_text`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/utils/secret_files.py)
     (mode `0600`).
2. **Over-redaction destroys some payloads.**
   - Values under password-like keys are always redacted, even when they are payloads: SQLi in
     `password=`, NoSQL `{"$ne": null}`.
   - The finding keeps the payload class, but the exact string is lost. The spec should accept
     this explicitly; the alternative is guessing which passwords "look like payloads", which
     fails open.
3. **Memory loses working credentials.**
   - The compaction prompt keeps credentials because they are useful within a scan. After
     redaction, a later scan knows *that* a credential existed, and where, but not its value.
   - If cross-scan reuse of credentials is wanted, it needs an explicit, encrypted,
     user-approved channel. That is a product decision for the spec, not something redaction
     can provide.
4. **Hashes are kept.**
   - The ticket treats hashes as benign, and they are evidence.
   - A dumped bcrypt or NTLM hash is crackable credential material. The prototype keeps
     `password_hash=$2b$…` (X02); secretmask redacts it.
   - The spec should make this call. A sensible default: keep file and commit hashes, and
     redact values under `*hash*`/`ntlm` keys inside credential dumps.
5. **Maintenance and bugs in a hand-written set.**
   - The prototype was written by the same author as the corpus. Its first run had 3 false
     positives, and the holdout found 4 false positives and 5 misses. The demo found a context
     bug and an idempotency bug.
   - This only works with the fixture corpus in CI and a rule for adding a fixture with every
     rule change.
   - Vendored provider rules drift from upstream. Re-sync them on a schedule and keep the MIT
     attribution.
6. **Never copy trufflehog detectors** (AGPL-3.0) into Apache-2.0 Strix
   ([repo](https://github.com/trufflesecurity/trufflehog)).
7. **If detect-secrets is chosen anyway**, the integrator owns the following:
   - the replacement step
   - the temp-file requirement (failure mode 1)
   - the prefix-only GitHub value and the private-key body (2, 4)
   - process-global settings (5)
   - an upstream with no release since May 2024 and about 100 open issues and 99 open PRs
     ([repo](https://github.com/Yelp/detect-secrets))
8. **Run artifacts stay unredacted.** Memory redaction does not protect `strix_runs/<run>/`.
   It only stops secrets spreading into a long-lived, cross-scan store.

## Sources

Strix (at `cf6205d`):
- [`strix/llm/compaction.py`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/llm/compaction.py#L95-L123)
- [`strix/report/state.py`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L69-L99)
- [`containers/Dockerfile`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/containers/Dockerfile#L182-L190)
- [`pyproject.toml`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/pyproject.toml)
- [`strix/utils/secret_files.py`](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/utils/secret_files.py)

Yelp detect-secrets:
- [PyPI](https://pypi.org/project/detect-secrets/)
- [repo](https://github.com/Yelp/detect-secrets)
- [commits](https://github.com/Yelp/detect-secrets/commits/master)
- [CHANGELOG](https://github.com/Yelp/detect-secrets/blob/master/CHANGELOG.md)
- [README](https://github.com/Yelp/detect-secrets/blob/master/README.md)
- [filters doc](https://github.com/Yelp/detect-secrets/blob/master/docs/filters.md)
- source at v1.5.0:
  - [`plugins/base.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/base.py)
  - [`plugins/github_token.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/github_token.py)
  - [`plugins/jwt.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/jwt.py)
  - [`plugins/private_key.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/private_key.py)
  - [`plugins/high_entropy_strings.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/plugins/high_entropy_strings.py)
  - [`settings.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/settings.py)
  - [`core/scan.py`](https://github.com/Yelp/detect-secrets/blob/v1.5.0/detect_secrets/core/scan.py)

bc-detect-secrets:
- [PyPI](https://pypi.org/project/bc-detect-secrets/)
- [commits](https://github.com/bridgecrewio/detect-secrets/commits/master)
- [`plugins/private_key.py`](https://github.com/bridgecrewio/detect-secrets/blob/master/detect_secrets/plugins/private_key.py)

secretmask:
- [PyPI](https://pypi.org/project/secretmask/)
- [repo](https://github.com/JaviLianes8/secretmask)

leakkill:
- [PyPI](https://pypi.org/project/leakkill/)
- [repo](https://github.com/ayushanand27/leakkill)

Presidio:
- [PyPI analyzer](https://pypi.org/project/presidio-analyzer/)
- [repo](https://github.com/data-privacy-stack/presidio)
- [supported entities](https://github.com/data-privacy-stack/presidio/blob/main/docs/supported_entities.md)
- [project transition](https://github.com/data-privacy-stack/presidio/blob/main/docs/project_transition.md)

LLM Guard:
- [PyPI](https://pypi.org/project/llm-guard/)
- [`input_scanners/secrets.py`](https://github.com/protectai/llm-guard/blob/main/llm_guard/input_scanners/secrets.py)

ggshield:
- [PyPI](https://pypi.org/project/ggshield/)
- [README](https://github.com/GitGuardian/ggshield)

gitleaks:
- [`config/gitleaks.toml`](https://github.com/gitleaks/gitleaks/blob/master/config/gitleaks.toml)
- [LICENSE (MIT)](https://github.com/gitleaks/gitleaks/blob/master/LICENSE)
- [releases](https://github.com/gitleaks/gitleaks/releases)
- [commits](https://github.com/gitleaks/gitleaks/commits/master)

betterleaks:
- [repo](https://github.com/betterleaks/betterleaks)
- [`config/betterleaks.toml`](https://github.com/betterleaks/betterleaks/blob/main/config/betterleaks.toml)
- [LICENSE (MIT)](https://github.com/betterleaks/betterleaks/blob/main/LICENSE)
- launch coverage (secondary): [Help Net Security](https://www.helpnetsecurity.com/2026/03/19/betterleaks-open-source-secrets-scanner/)

trufflehog:
- [repo (AGPL-3.0)](https://github.com/trufflesecurity/trufflehog)

LanceDB:
- [`python/python/lancedb/table.py`](https://github.com/lancedb/lancedb/blob/main/python/python/lancedb/table.py) (`optimize` docstring: `cleanup_older_than` defaults to 7 days)
