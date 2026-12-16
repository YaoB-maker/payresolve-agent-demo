from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


PATTERNS = {
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "openai_style_key": re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "slack_token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
}
SKIP_DIRS = {
    ".git",
    ".venv",
    ".tools",
    "node_modules",
    "dist",
    "__pycache__",
    ".pytest_cache",
    "test-results",
    "html-report",
}
TEXT_SUFFIXES = {
    "",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".json",
    ".yml",
    ".yaml",
    ".md",
    ".txt",
    ".toml",
    ".ini",
    ".conf",
    ".ps1",
    ".sh",
    ".dockerfile",
    ".example",
    ".env",
}


def iter_files(root: Path, include_artifacts: bool):
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in SKIP_DIRS for part in relative.parts):
            continue
        if not include_artifacts and relative.parts and relative.parts[0] == "artifacts":
            continue
        if path.name.lower() == "dockerfile":
            yield path
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if path.stat().st_size > 5_000_000:
            continue
        yield path


def scan(root: Path, include_artifacts: bool) -> list[dict[str, str | int]]:
    findings: list[dict[str, str | int]] = []
    for path in iter_files(root, include_artifacts):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for pattern_name, pattern in PATTERNS.items():
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                findings.append(
                    {
                        "path": str(path.relative_to(root)),
                        "line": line,
                        "pattern": pattern_name,
                    }
                )
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan tracked-style text files for secret patterns.")
    parser.add_argument("--root", default=".", help="Workspace root")
    parser.add_argument(
        "--include-artifacts",
        action="store_true",
        help="Also scan generated artifacts (may contain synthetic test data)",
    )
    args = parser.parse_args()
    findings = scan(Path(args.root).resolve(), args.include_artifacts)
    if findings:
        for finding in findings:
            print(
                f"SECRET_SCAN_FINDING path={finding['path']} "
                f"line={finding['line']} pattern={finding['pattern']}"
            )
        print(f"secret scan failed: {len(findings)} finding(s)")
        return 1
    print("secret scan passed: 0 findings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
