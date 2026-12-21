"""Provider token patterns adapted from Gitleaks v8.30.1.

https://github.com/gitleaks/gitleaks/blob/v8.30.1/config/gitleaks.toml
Equivalent prefixes are grouped. Accept synthetic values and consume the
whole token rather than relying on upstream trailing delimiters or allowlists.

MIT License

Copyright (c) 2019 Zachary Rice

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

PROVIDER_PATTERNS = {
    "aws": r"\b(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b",
    "github": r"(?:gh[pousr]_[a-zA-Z0-9]{36,}|github_pat_\w{82,})",
    "gitlab": r"glpat-[\w-]{20,}(?:\.[a-z0-9]{9})?",
    "slack": r"(?:xox[bpaeros]|xapp)-[\w-]{10,}",
    "slack-webhook": r"(?<=hooks\.slack\.com/)(?:services|workflows|triggers)/[\w+/-]{30,}",
    "stripe": r"(?:[sr]k_(?:test|live|prod)_|whsec_)[a-zA-Z0-9]{10,}",
    "google": r"AIza[\w-]{35,}",
    "openai": r"sk-(?:(?:proj|svcacct|admin)-[\w-]{30,}|[a-zA-Z0-9]{20}T3BlbkFJ[a-zA-Z0-9]{20})",
    "anthropic": r"sk-ant-(?:admin01|api03)-[\w-]{30,}",
    "npm": r"npm_[a-zA-Z0-9]{36,}",
    "sendgrid": r"SG\.[\w=-]{22}\.[\w=-]{43,}",
    "twilio": r"SK[a-fA-F0-9]{32}",
    "vault": r"hvs\.[\w-]{20,}",
}
