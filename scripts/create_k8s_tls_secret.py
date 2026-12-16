from __future__ import annotations

import argparse
import base64
import datetime as dt
import ipaddress
import json
import secrets
import subprocess
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def build_certificate(hostname: str) -> tuple[bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "PayResolve Local Demo"),
            x509.NameAttribute(NameOID.COMMON_NAME, hostname),
        ]
    )
    now = dt.datetime.now(dt.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName(hostname),
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    private_bytes = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_bytes = certificate.public_bytes(serialization.Encoding.PEM)
    return cert_bytes, private_bytes


def _apply_runtime_secret(namespace: str, name: str) -> bool:
    existing = subprocess.run(
        ["kubectl", "-n", namespace, "get", "secret", name],
        check=False,
        capture_output=True,
        text=True,
    )
    if existing.returncode == 0:
        print(f"Runtime secret {name} already exists in namespace {namespace}.")
        return False
    values = {
        "SESSION_SECRET": secrets.token_urlsafe(32),
        "AGNES_API_KEY": "",
        "OBJECT_STORE_ACCESS_KEY": "payresolve",
        "OBJECT_STORE_SECRET_KEY": secrets.token_urlsafe(24),
    }
    manifest = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": name, "namespace": namespace},
        "type": "Opaque",
        "data": {
            key: base64.b64encode(value.encode("utf-8")).decode("ascii")
            for key, value in values.items()
        },
    }
    with tempfile.TemporaryDirectory(prefix="payresolve_runtime_secret_") as directory:
        manifest_path = Path(directory) / "secret.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False),
            encoding="utf-8",
        )
        subprocess.run(
            ["kubectl", "apply", "-f", str(manifest_path)],
            check=True,
        )
    print(f"Runtime secret {name} created in namespace {namespace}.")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create local TLS and runtime secrets for PayResolve."
    )
    parser.add_argument("--namespace", default="payresolve")
    parser.add_argument("--secret-name", default="payresolve-tls")
    parser.add_argument("--runtime-secret-name", default="payresolve-secrets")
    parser.add_argument(
        "--skip-runtime",
        action="store_true",
        help="Create only the TLS secret.",
    )
    parser.add_argument("--hostname", default="payresolve.local")
    args = parser.parse_args()

    cert, key = build_certificate(args.hostname)
    with tempfile.TemporaryDirectory(prefix="payresolve_tls_") as directory:
        base = Path(directory)
        cert_path = base / "tls.crt"
        key_path = base / "tls.key"
        manifest_path = base / "secret.yaml"
        cert_path.write_bytes(cert)
        key_path.write_bytes(key)
        result = subprocess.run(
            [
                "kubectl",
                "create",
                "secret",
                "tls",
                args.secret_name,
                "--namespace",
                args.namespace,
                f"--cert={cert_path}",
                f"--key={key_path}",
                "--dry-run=client",
                "-o",
                "yaml",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        manifest_path.write_text(result.stdout, encoding="utf-8")
        subprocess.run(
            ["kubectl", "apply", "-f", str(manifest_path)],
            check=True,
        )
    if not args.skip_runtime:
        _apply_runtime_secret(args.namespace, args.runtime_secret_name)
    print(
        f"Local secrets ready in namespace {args.namespace}; "
        f"TLS hostname {args.hostname}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
