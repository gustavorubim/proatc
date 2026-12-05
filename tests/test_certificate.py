"""The certificate the ToLiss is answered with over https (certificate.py)."""

import dataclasses
import socket
import ssl
import sys
import urllib.error
import urllib.request

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtendedKeyUsageOID, ExtensionOID, NameOID

from proatc import certificate
from proatc.datalink import Server


@pytest.fixture(scope="module")
def made():
    return certificate.make()


def certificates(made):
    leaf, authority = x509.load_pem_x509_certificates(made.chain)
    return leaf, authority


def test_the_certificate_is_for_hoppies_names_and_vouched_for_by_the_authority(made):
    leaf, authority = certificates(made)
    assert authority.public_bytes(serialization.Encoding.DER) == made.authority
    names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    assert names == ["www.hoppie.nl", "hoppie.nl"]
    assert leaf.issuer == authority.subject and authority.issuer == authority.subject
    leaf.verify_directly_issued_by(authority)
    assert not leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value == x509.ExtendedKeyUsage(
        [ExtendedKeyUsageOID.SERVER_AUTH]
    )


def test_the_authority_can_vouch_for_hoppies_names_only(made):
    _, authority = certificates(made)
    assert authority.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == certificate.AUTHORITY
    limits = authority.extensions.get_extension_for_oid(ExtensionOID.NAME_CONSTRAINTS)
    assert limits.critical
    assert limits.value.permitted_subtrees == [x509.DNSName("hoppie.nl")]
    assert {str(one.value) for one in limits.value.excluded_subtrees} == {"0.0.0.0/0", "::/0"}
    basic = authority.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert basic.ca and basic.path_length == 0


def test_the_authoritys_key_is_not_kept(made):
    """Only the certificate's own key leaves make(): nothing else could be vouched for, ever."""
    assert [field.name for field in dataclasses.fields(made)] == ["authority", "chain", "key", "revoked"]
    leaf, authority = certificates(made)
    key = serialization.load_pem_private_key(made.key, None).public_key()
    as_der = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    assert key.public_bytes(*as_der) == leaf.public_key().public_bytes(*as_der)
    assert key.public_bytes(*as_der) != authority.public_key().public_bytes(*as_der)


def test_each_computer_makes_its_own():
    assert certificate.make().authority != certificate.make().authority


def test_the_list_of_withdrawn_certificates_is_the_authoritys_and_empty(made):
    _, authority = certificates(made)
    listed = x509.load_der_x509_crl(made.revoked)
    assert listed.is_signature_valid(authority.public_key()) and len(list(listed)) == 0
    leaf, _ = certificates(made)
    points = leaf.extensions.get_extension_for_class(x509.CRLDistributionPoints).value
    assert points[0].full_name[0].value == f"http://www.hoppie.nl{certificate.REVOKED_PATH}"


def test_it_is_kept_and_forgotten(made, tmp_path):
    assert certificate.authority(tmp_path) is None and certificate.context(tmp_path) is None
    certificate.keep(made, tmp_path)
    assert certificate.authority(tmp_path) == made.authority and certificate.revoked(tmp_path) == made.revoked
    assert isinstance(certificate.context(tmp_path), ssl.SSLContext)
    if sys.platform != "win32":
        assert (tmp_path / certificate.KEY).stat().st_mode & 0o777 == 0o600
    certificate.forget(tmp_path)
    assert certificate.authority(tmp_path) is None and list(tmp_path.iterdir()) == []


def test_a_secure_connection_is_answered_for_both_names_and_no_other(made, tmp_path):
    certificate.keep(made, tmp_path)
    server = Server(None, port=0, context=certificate.context(tmp_path))
    port = server.server_address[1]
    trusting = ssl.create_default_context(cadata=made.authority)
    try:
        for name in ("www.hoppie.nl", "hoppie.nl"):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as plain:
                with trusting.wrap_socket(plain, server_hostname=name) as client:
                    assert client.version() in ("TLSv1.2", "TLSv1.3")
        with pytest.raises(ssl.SSLCertVerificationError):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as plain:
                trusting.wrap_socket(plain, server_hostname="example.com")
    finally:
        server.stop()


def test_the_list_of_withdrawn_certificates_is_given_on_hoppies_name(made):
    server = Server(None, port=0, revoked=made.revoked)
    address = f"http://127.0.0.1:{server.server_address[1]}{certificate.REVOKED_PATH}"
    try:
        asked = urllib.request.Request(address, headers={"Host": "www.hoppie.nl"})
        with urllib.request.urlopen(asked, timeout=5) as answer:
            assert answer.read() == made.revoked and answer.headers["Content-Type"] == "application/pkix-crl"
        with pytest.raises(urllib.error.HTTPError):  # another name
            urllib.request.urlopen(urllib.request.Request(address, headers={"Host": "example.com"}), timeout=5)
    finally:
        server.stop()
    plain = Server(None, port=0)  # none kept: none given
    try:
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{plain.server_address[1]}{certificate.REVOKED_PATH}", timeout=5)
    finally:
        plain.stop()
