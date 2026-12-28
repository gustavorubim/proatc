"""The certificate the ToLiss is answered with: the ToLiss asks Hoppie's server over https only.

Each computer makes its own when the ToLiss is connected (aircraftlink.py). An authority of its own vouches for one
certificate, for Hoppie's names, and its key is then thrown away: it is never written anywhere, so nothing can be
vouched for again. Windows is told to trust the authority, which is itself limited to Hoppie's names, and forgets it
when the ToLiss is disconnected. What stays on this computer is the certificate, its key, and the authority's own
certificate and empty list of withdrawn certificates (which Windows may ask for while it checks).
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import ssl
from dataclasses import dataclass
from pathlib import Path

from proatc.aircraftlink import AUTHORITY, NAMES  # Windows' list of trusted authorities shows it by this name

REVOKED_PATH = "/proatc/datalink.crl"  # asked for on Hoppie's name, which leads here
YEARS = 10
CHAIN, KEY, AUTHORITY_FILE, REVOKED_FILE = "datalink.pem", "datalink.key", "authority.cer", "datalink.crl"


@dataclass(frozen=True)
class Made:
    """A new certificate, before it is kept: the authority to trust, then what the server needs."""

    authority: bytes  # DER
    chain: bytes  # PEM: the certificate, then the authority's
    key: bytes  # PEM, the certificate's own
    revoked: bytes  # DER: the authority's list of withdrawn certificates, empty


def make(now: dt.datetime | None = None) -> Made:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = (now or dt.datetime.now(dt.UTC)).replace(microsecond=0)
    start, end = now - dt.timedelta(days=1), now + dt.timedelta(days=365 * YEARS)
    authority_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, AUTHORITY)])
    authority = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(authority_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )  # fmt: skip
        # Hoppie's names only, and no address: even with its key, it could not vouch for anything else.
        .add_extension(
            x509.NameConstraints(
                permitted_subtrees=[x509.DNSName(NAMES[-1])],
                excluded_subtrees=[
                    x509.IPAddress(ipaddress.ip_network("0.0.0.0/0")),
                    x509.IPAddress(ipaddress.ip_network("::/0")),
                ],
            ),
            critical=True,
        )  # fmt: skip
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(authority_key.public_key()), critical=False)
        .sign(authority_key, hashes.SHA256())
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    revoked_at = f"http://{NAMES[0]}{REVOKED_PATH}"
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, NAMES[0])]))
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(one) for one in NAMES]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )  # fmt: skip
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(authority_key.public_key()), critical=False)
        .add_extension(
            x509.CRLDistributionPoints([x509.DistributionPoint([x509.UniformResourceIdentifier(revoked_at)], None, None, None)]),
            critical=False,
        )
        .sign(authority_key, hashes.SHA256())
    )
    revoked = (
        x509.CertificateRevocationListBuilder()
        .issuer_name(name)
        .last_update(start)
        .next_update(end)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(authority_key.public_key()), critical=False)
        .add_extension(x509.CRLNumber(1), critical=False)
        .sign(authority_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    return Made(
        authority=authority.public_bytes(serialization.Encoding.DER),
        chain=certificate.public_bytes(pem) + authority.public_bytes(pem),
        key=key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
        revoked=revoked.public_bytes(serialization.Encoding.DER),
    )  # the authority's key goes out of scope here, never written


def keep(made: Made, folder: Path) -> None:
    """Keep a certificate once Windows trusts its authority. The key is readable by this user only."""
    folder.mkdir(parents=True, exist_ok=True)
    key = folder / KEY
    descriptor = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as file:
        file.write(made.key)
    os.chmod(key, 0o600)
    for name, data in ((CHAIN, made.chain), (AUTHORITY_FILE, made.authority), (REVOKED_FILE, made.revoked)):
        (folder / name).write_bytes(data)  # allowed(write): made anew each time the pilot asks for a certificate


def forget(folder: Path) -> None:
    for name in (KEY, CHAIN, AUTHORITY_FILE, REVOKED_FILE):
        (folder / name).unlink(missing_ok=True)


def authority(folder: Path) -> bytes | None:
    """The kept authority's certificate (DER), or None without a whole certificate kept."""
    if not all((folder / name).is_file() for name in (KEY, CHAIN, AUTHORITY_FILE, REVOKED_FILE)):
        return None
    return (folder / AUTHORITY_FILE).read_bytes()


def revoked(folder: Path) -> bytes | None:
    path = folder / REVOKED_FILE
    return path.read_bytes() if path.is_file() else None


def context(folder: Path) -> ssl.SSLContext | None:
    """The server's side of a secure connection, or None without a certificate kept."""
    if authority(folder) is None:
        return None
    made = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    made.minimum_version = ssl.TLSVersion.TLSv1_2
    made.load_cert_chain(folder / CHAIN, folder / KEY)
    return made
