"""Offline regression tests for generated fingerprint expectations."""

import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import struct
import sys

import pytest
import yaml
from th1.tls.signature import TLSClientHelloSignature
from th1.tls.extensions import TLSExtensionSignature
from th1.http2.signature import HTTP2Signature

from test_impersonate import _assert_http3_signature, _assert_partial_tls_signature


spec = importlib.util.spec_from_file_location(
    "generate_fingerprints",
    Path(__file__).resolve().parents[1] / "scripts/generate_fingerprints.py",
)
generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


@pytest.fixture
def profile():
    return {
        "name": "example",
        "fingerprint": {
            "client": "example", "client_version": "1", "os": "test", "os_version": "1",
            "tls_ciphers": ["TLS_AES_128_GCM_SHA256", "TLS_AES_256_GCM_SHA384"],
            "tls_grease": True,
            "tls_permute_extensions": True,
            "tls_extension_order": "10-13-27",
            "tls_supported_groups": ["X25519", "P-256"],
            "tls_signature_hashes": ["ecdsa_secp256r1_sha256", "rsa_pss_rsae_sha256"],
            "tls_cert_compression": ["brotli"],
            "headers": {"user-agent": "example"},
            "http2_settings": "1:65536;6:262144",
            "http2_pseudo_headers_order": "masp",
            "http3_settings": "1:65536;7:100;GREASE",
            "http3_pseudo_headers_order": "masp",
            "http3_tls_signature_hashes": ["rsa_pss_rsae_sha256", "ecdsa_secp256r1_sha256"],
            "quic_cid_length": "webkit",
            "quic_initial_packet_number": 1,
            "quic_transport_parameters": "12584:0x4f524947;15:AUTO;4:15728640;GREASE",
            "http3_headers": {"user-agent": "example-h3", "cookie": ""},
        },
    }


@pytest.fixture
def tls_capture():
    return {
        "record_version": "TLS_VERSION_1_0",
        "handshake_version": "TLS_VERSION_1_2",
        "session_id_length": 32,
        "comp_methods": [0],
        "ciphersuites": ["GREASE", 4865, 4866],
        "extensions": [
            {"type": "supported_groups", "length": 8, "supported_groups": ["GREASE", 29, 23]},
            {"type": "signature_algorithms", "length": 6, "sig_hash_algs": [1027, 2052]},
            {"type": "compress_certificate", "length": 3, "algorithms": [2]},
        ],
    }


def test_generated_protocols(profile):
    signature = generator.render_signature(profile, "example", 32)["signature"]
    assert "http2" in signature
    assert signature["tls_client_hello"] == {
        "partial": True,
        "ciphersuites": [4865, 4866],
        "extensions": [
            {"type": "supported_groups", "supported_groups": [29, 23]},
            {"type": "signature_algorithms", "sig_hash_algs": [1027, 2052]},
            {"type": "compress_certificate", "algorithms": [2]},
        ],
        "grease": True,
    }
    assert signature["http3"]["headers"] == {"user-agent": "example-h3"}
    assert signature["http3"]["settings"] == "1:65536;7:100;GREASE"


@pytest.mark.parametrize("client,version,target,options,initial,first,increment", [
    ("firefox", "132", "firefox132", {}, 131072, 3, 12451840),
    ("firefox", "133.0.3", "firefox133", {}, 131072, 3, 12451840),
    ("firefox", "160", "alias", {}, 32768, 3, 12550144),
    ("firefox", "160", "alias", {"http2_streams": "0"}, 131072, 1, 0),
    ("firefox", "160", "alias", {"http2_streams": "7:0"}, 131072, 7, 0),
    ("tor", "14.5", "tor145", {}, 131072, 15, 0),
    ("example", "1", "example", {}, 131072, 1, 0),
    ("example", "1", "example", {"http2_streams": "5:100000"}, None, 5, 34465),
    ("example", "1", "example", {"http2_streams": "7:32768"}, 32768, 7, 0),
    ("example", "1", "example", {"http2_streams": "9:32768"}, 65535, 9, 0),
])
def test_http2_streams(profile, client, version, target, options, initial, first, increment):
    fp = profile["fingerprint"]
    fp.update(client=client, client_version=version, http_version="v2", tls_version="1.2",
              http2_settings="2:0" if initial is None else f"2:0;4:{initial}",
              http2_window_update=12517377, **options)
    preset = generator.render_preset(profile, target, 32)
    expected = options.get("http2_streams", {3: "3:12582912", 15: "15:0"}.get(first))
    if expected and expected != "0":
        assert f'.http2_streams = "{expected}",' in preset
    else:
        assert ".http2_streams" not in preset
    sig = generator.render_signature(profile, target, 32)["signature"]["http2"]
    frames = HTTP2Signature.from_dict(sig).frames
    assert [(f.frame_type, f.stream_id) for f in frames[:3]] == [
        ("SETTINGS", 0), ("WINDOW_UPDATE", 0), ("HEADERS", first),
    ]
    assert frames[1].window_size_increment == 12517377
    if increment:
        assert frames[3].to_dict() == {
            "frame_type": "WINDOW_UPDATE", "stream_id": first,
            "window_size_increment": increment,
        }
    assert len(frames) == (4 if increment else 3)


def test_http2_streams_with_default_connection_settings(profile):
    fp = profile["fingerprint"]
    del fp["http2_settings"]
    fp["http2_streams"] = "3:12582912"
    frames = generator.render_signature(profile, "example", 32)["signature"]["http2"]["frames"]
    assert {"key": 4, "value": 6291456} in frames[0]["settings"]
    assert frames[1]["window_size_increment"] == 15663105
    assert frames[3] == {
        "frame_type": "WINDOW_UPDATE", "stream_id": 3,
        "window_size_increment": 6291456,
    }


@pytest.mark.parametrize("streams", ["2:1", "0:2", "3:0:0:201", "3:2147483648", "3:-1"])
def test_invalid_http2_streams(profile, streams):
    profile["fingerprint"].update(http_version="v2", tls_version="1.2", http2_streams=streams)
    for render in (generator.render_preset, generator.render_signature):
        with pytest.raises(ValueError, match="http2_streams"):
            render(profile, "example", 32)


@pytest.mark.parametrize("source,dest", [
    ("tls_supported_groups", "curves"),
    ("http3_tls_supported_groups", "http3_curves"),
    ("tls_signature_hashes", "sig_hash_algs"),
    ("http3_tls_signature_hashes", "http3_sig_hash_algs"),
    ("tls_cert_compression", "cert_compression"),
    ("tls_delegated_credentials", "tls_delegated_credentials"),
    ("tls_trust_anchors", "tls_trust_anchors"),
])
def test_null_optional_tls_list(profile, source, dest):
    fp = profile["fingerprint"]
    fp.update(http_version="v2", tls_version="1.2")
    fp.pop(source, None)
    expected = generator.render_signature(profile, "example", 32)
    fp[source] = None
    assert f".{dest} = NULL," in generator.render_preset(profile, "example", 32)
    assert generator.render_signature(profile, "example", 32) == expected


def test_partial_tls_matches_capture(profile, tls_capture):
    expected = generator.render_tls_signature(profile["fingerprint"])
    actual = TLSClientHelloSignature.from_dict(tls_capture)
    _assert_partial_tls_signature(actual, expected, False)
    # Unknown packet metadata must not be inferred from curl options.
    tls_capture["session_id_length"] = 0
    tls_capture["extensions"].reverse()
    actual = TLSClientHelloSignature.from_dict(tls_capture)
    _assert_partial_tls_signature(actual, expected, True)
    with pytest.raises(AssertionError):
        _assert_partial_tls_signature(actual, expected, False)


@pytest.mark.parametrize("client,version", [("example", "1"), ("chrome", "151"), ("chrome", "154")])
@pytest.mark.parametrize("enabled", [False, True])
def test_tls_grease_sigalgs(profile, tls_capture, enabled, client, version):
    fp = profile["fingerprint"]
    fp.update(client=client, client_version=version,
              http_version="v2", tls_version="1.2", tls_grease_sigalgs=enabled)
    preset = generator.render_preset(profile, "example", 32)
    assert f".tls_grease_sigalgs = {str(enabled).lower()}," in preset
    expected = generator.render_tls_signature(fp)
    extension = tls_capture["extensions"][1]
    if enabled:
        extension["sig_hash_algs"].insert(0, -1)
        extension["length"] += 2
    _assert_partial_tls_signature(
        TLSClientHelloSignature.from_dict(tls_capture), expected, True,
    )
    # Presence is profile-specific, even when general TLS GREASE is enabled.
    if enabled:
        extension["sig_hash_algs"].pop(0)
    else:
        extension["sig_hash_algs"].insert(0, -1)
    with pytest.raises(AssertionError, match="signature_algorithms.sig_hash_algs"):
        _assert_partial_tls_signature(
            TLSClientHelloSignature.from_dict(tls_capture), expected, True,
        )


@pytest.mark.parametrize("client,version,enabled", [
    ("chrome", "151", False),
    ("chrome", "151.0.7900.0", False),
    ("chrome", "152", True),
    ("chrome", "153", True),
    ("chrome", "154.0.8037.0", True),
    ("Chrome", 154, True),
    ("chrome", "158", True),
    ("chrome", "", False),
    ("chrome", "unknown", False),
    ("chrome", None, False),
    ("firefox", "154", False),
    ("safari", "27", False),
    ("example", "154", False),
])
def test_tls_grease_sigalgs_browser_default(profile, client, version, enabled):
    fp = profile["fingerprint"]
    fp.update(client=client, client_version=version,
              http_version="v2", tls_version="1.2")
    original = copy.deepcopy(profile)
    preset = generator.render_preset(profile, "custom_alias", 32)
    signature = generator.render_signature(profile, "custom_alias", 32)["signature"]
    extension = next(ext for ext in signature["tls_client_hello"]["extensions"]
                     if ext["type"] == "signature_algorithms")
    assert (".tls_grease_sigalgs = true," in preset) == enabled
    assert extension["sig_hash_algs"] == ([-1] if enabled else []) + [1027, 2052]
    assert signature["http3"] == generator.render_http3_signature(original["fingerprint"], 32)
    assert profile == original


@pytest.mark.parametrize("key", [
    "http3_tls_signature_hashes", "quic_cid_length", "quic_initial_packet_number",
])
@pytest.mark.parametrize("missing", [True, False], ids=["absent", "null"])
def test_chrome_http3_requires_captured_options(profile, key, missing):
    fp = profile["fingerprint"]
    fp.update(client="Chrome", http_version="v2", tls_version="1.2")
    if missing:
        del fp[key]
    else:
        fp[key] = None
    with pytest.raises(ValueError, match=f"example: .*{key}"):
        generator.render_preset(profile, "custom_alias", 32)


@pytest.mark.parametrize("key,value", [
    ("http3_tls_signature_hashes", []),
    ("http3_tls_signature_hashes", [""]),
    ("http3_tls_signature_hashes", "rsa_pkcs1_sha256"),
    ("quic_cid_length", "unknown"),
    ("quic_initial_packet_number", False),
    ("quic_initial_packet_number", "1"),
    ("quic_initial_packet_number", -2),
    ("quic_initial_packet_number", 2147483648),
])
def test_invalid_chrome_http3_options(profile, key, value):
    fp = profile["fingerprint"]
    fp.update(client="chrome", http_version="v2", tls_version="1.2")
    fp[key] = value
    with pytest.raises(ValueError, match=key):
        generator.render_preset(profile, "example", 32)


@pytest.mark.parametrize("packet_number", [-1, 0, 7, 2147483647])
def test_chrome_http3_preserves_capture(profile, packet_number):
    fp = profile["fingerprint"]
    fp.update(http_version="v2", tls_version="1.2", client="chrome", client_version="154",
              quic_cid_length="firefox", quic_initial_packet_number=packet_number)
    preset = generator.render_preset(profile, "example", 32)
    assert '.http3_sig_hash_algs = "rsa_pss_rsae_sha256:ecdsa_secp256r1_sha256",' in preset
    assert '.quic_cid_length = "firefox",' in preset
    assert f".quic_initial_packet_number = {packet_number}," in preset


@pytest.mark.parametrize("client", ["chrome", "firefox"])
def test_quic_options_optional_outside_chrome_http3(profile, client):
    fp = profile["fingerprint"]
    fp.update(http_version="v2", tls_version="1.2", client=client)
    if client == "chrome":
        del fp["http3_settings"]
        del fp["quic_transport_parameters"]
    for key in ("http3_tls_signature_hashes", "quic_cid_length", "quic_initial_packet_number"):
        del fp[key]
    preset = generator.render_preset(profile, "example", 32)
    assert "quic_initial_packet_number" not in preset
    assert "quic_cid_length" not in preset
    assert "http3_sig_hash_algs" not in preset


@pytest.mark.parametrize("shared", [True, False, None])
def test_quic_shared_packet_number(profile, shared):
    fp = profile["fingerprint"]
    fp.update(http_version="v2", tls_version="1.2", client="chrome", client_version="154")
    if shared is not None:
        fp["quic_shared_packet_number"] = shared
    preset = generator.render_preset(profile, "example", 32)
    if shared is None:
        assert "quic_shared_packet_number" not in preset
    else:
        assert f".quic_shared_packet_number = {str(shared).lower()}," in preset


@pytest.mark.parametrize("value", [1, 0, "true"])
def test_invalid_quic_shared_packet_number(profile, value):
    fp = profile["fingerprint"]
    fp.update(http_version="v2", tls_version="1.2", client="chrome", client_version="154")
    fp["quic_shared_packet_number"] = value
    with pytest.raises(ValueError, match="quic_shared_packet_number"):
        generator.render_preset(profile, "example", 32)


@pytest.mark.parametrize("missing", ["extension", "hashes"])
def test_tls_grease_sigalgs_requires_algorithms(profile, missing):
    fp = profile["fingerprint"]
    fp["tls_grease_sigalgs"] = True
    del fp["tls_signature_hashes"]
    if missing == "extension":
        fp["tls_extension_order"] = "10-27"
    with pytest.raises(ValueError, match="tls_grease_sigalgs requires"):
        generator.render_tls_signature(fp)


@pytest.mark.parametrize("client,version,override,permute", [
    ("chrome", "152", None, True),
    ("chrome", "153", None, True),
    ("Chrome", "154.0.8037.0", None, False),
    ("chrome", "158", None, False),
    ("example", "1", None, False),
    ("chrome", "unknown", None, False),
    ("chrome", "152", False, False),
    ("chrome", "154", True, True),
])
def test_trust_anchor_permutation_policy(profile, tls_capture, client, version, override, permute):
    fp = profile["fingerprint"]
    fp.update(client=client, client_version=version, http_version="v2", tls_version="1.2",
              tls_grease_sigalgs=False, tls_extension_order="10-13-27-51764",
              tls_trust_anchors=["11129.9.1", "44947.2.1", "129"])
    if override is not None:
        fp["tls_trust_anchors_permute"] = override
    original = copy.deepcopy(fp)
    preset = generator.render_preset(profile, "custom_alias", 32)
    assert f".tls_trust_anchors_permute = {str(permute).lower()}," in preset
    expected = generator.render_tls_signature(fp)
    assert expected["trust_anchors_permute"] is permute
    # Encoded-byte ordering differs from both numeric and dotted-string order.
    configured = ["d6790901", "82df130201", "8101"]
    encoded_order = ["8101", "82df130201", "d6790901"]
    assert expected["extensions"][-1]["trust_anchor_ids"] == (
        configured if permute else encoded_order
    )
    assert fp == original

    def compare(ids):
        wire_ids = [bytes.fromhex(value) for value in ids]
        payload = b"".join(bytes([len(value)]) + value for value in wire_ids)
        payload = struct.pack("!H", len(payload)) + payload
        ext = TLSExtensionSignature.from_bytes(struct.pack("!HH", 51764, len(payload)) + payload)
        capture = copy.deepcopy(tls_capture)
        capture["extensions"].append(ext.to_dict())
        _assert_partial_tls_signature(TLSClientHelloSignature.from_dict(capture), expected, True)

    compare(encoded_order)
    if not permute:
        # Omitted expectation metadata must also require sorted wire order.
        del expected["trust_anchors_permute"]
        compare(encoded_order)
        with pytest.raises(AssertionError, match="trust_anchor_ids"):
            compare(configured)
    else:
        compare(configured)
    for wrong in (encoded_order[:-1], encoded_order + [encoded_order[0]], ["00"] + encoded_order[1:]):
        with pytest.raises(AssertionError, match="trust_anchor_ids"):
            compare(wrong)


@pytest.mark.parametrize("anchor,encoded", [
    ("0", "00"), ("129", "8101"), ("128.16384", "8100818000"),
    (" 44947.2.1 ", "82df130201"), ("11129.9.1", "d6790901"),
])
def test_trust_anchor_encoding(anchor, encoded):
    assert generator.trust_anchor_wire_id(anchor).hex() == encoded


@pytest.mark.parametrize("anchor", [
    "", "1.", ".1", "1..2", "-1", "abc", "01", "1.00", "1\n",
    str(2**64), "1." * 255 + "1",
])
def test_invalid_trust_anchor_is_rejected(profile, anchor):
    fp = profile["fingerprint"]
    fp.update(tls_extension_order="10-13-27-51764", tls_trust_anchors=[anchor])
    with pytest.raises(ValueError, match="trust anchor"):
        generator.render_tls_signature(fp)


def test_trust_anchors_require_extension(profile):
    profile["fingerprint"]["tls_trust_anchors"] = ["129"]
    with pytest.raises(ValueError, match="tls_trust_anchors requires extension 51764"):
        generator.render_tls_signature(profile["fingerprint"])


@pytest.mark.parametrize("field", ["ciphers", "groups", "signatures", "compression"])
def test_tls_mismatch_is_rejected(profile, tls_capture, field):
    if field == "ciphers":
        tls_capture["ciphersuites"].reverse()
    else:
        index, key = {"groups": (0, "supported_groups"),
                      "signatures": (1, "sig_hash_algs"),
                      "compression": (2, "algorithms")}[field]
        tls_capture["extensions"][index][key] = [999]
    with pytest.raises(AssertionError):
        _assert_partial_tls_signature(
            TLSClientHelloSignature.from_dict(tls_capture),
            generator.render_tls_signature(profile["fingerprint"]), True,
        )


@pytest.mark.parametrize("suffix", ["", "|20,8"])
@pytest.mark.parametrize("header_format", ["mapping", "list"])
def test_http3_normalization_and_mismatch(profile, suffix, header_format):
    expected = generator.render_http3_signature(profile["fingerprint"], 32)
    actual = {"http3": {
        "perk_text_normalized": "1:65536;7:100;GREASE|m,a,s,p|4:15728640;15:abcd;12584:4f524947;GREASE" + suffix,
        "headers": {"user-agent": "example-h3"},
    }}
    if header_format == "list":
        actual["http3"]["headers"] = [
            {"name": ":method", "value": "GET"},
            {"name": "user-agent", "value": "example-h3"},
        ]
    _assert_http3_signature(actual, expected)
    actual["http3"]["perk_text_normalized"] = actual["http3"]["perk_text_normalized"].replace("4:15728640", "4:1")
    with pytest.raises(AssertionError):
        _assert_http3_signature(actual, expected)


@pytest.mark.parametrize("header_format", ["mapping", "list"])
def test_http3_full_capture_checks_trailing_fields(header_format):
    fingerprint = "1:65536|m,a,s,p|15:AUTO|20,8"
    expected = {"perk_text_normalized": fingerprint, "headers": {"user-agent": "example"}}
    headers = ({"user-agent": "example"} if header_format == "mapping" else
               [{"name": "user-agent", "value": "example"}])
    actual = {"http3": {"perk_text_normalized": fingerprint, "headers": headers}}
    _assert_http3_signature(actual, expected)
    actual["http3"]["perk_text_normalized"] = fingerprint.replace("|20,8", "|8,8")
    with pytest.raises(AssertionError):
        _assert_http3_signature(actual, expected)


@pytest.mark.parametrize("parameter", ["17", "16741339"])
@pytest.mark.parametrize("observed,matches", [
    ("1@1,GREASE", True),
    ("1@GREASE,1", True),
    ("2@1,GREASE", False),
    ("1@1", False),
    ("1@GREASE", False),
    ("1@1,2,GREASE", False),
    ("1@2,GREASE", False),
    ("1@1,GREASE,GREASE", False),
    ("1@1,1,GREASE", False),
])
def test_http3_version_information_normalization(profile, parameter, observed, matches):
    profile["fingerprint"]["quic_transport_parameters"] = f"{parameter}:1@GREASE,1"
    expected = generator.render_http3_signature(profile["fingerprint"], 32)
    actual = {"http3": {
        "perk_text_normalized": f"1:65536;7:100;GREASE|m,a,s,p|{parameter}:{observed}|20,8",
        "headers": {"user-agent": "example-h3"},
    }}
    if matches:
        _assert_http3_signature(actual, expected)
    else:
        with pytest.raises(AssertionError):
            _assert_http3_signature(actual, expected)


def test_http3_chrome154_normalized_versions():
    doc = yaml.safe_load((Path(__file__).parent / "signatures/chrome154.yaml").read_text())
    expected = doc["signature"]["http3"]
    transport = expected["quic_transport_parameters"].replace("17:1@GREASE,1", "17:1@1,GREASE")
    actual = {"http3": {
        "perk_text_normalized": f"{expected['settings']}|m,a,s,p|{transport}|20,8",
        "headers": expected["headers"],
    }}
    _assert_http3_signature(actual, expected)


def test_http3_full_capture_keeps_exact_version_order():
    fingerprint = "1:65536|m,a,s,p|17:1@1,GREASE|20,8"
    expected = {"perk_text_normalized": fingerprint, "headers": {}}
    actual = {"http3": {
        "perk_text_normalized": fingerprint.replace("1@1,GREASE", "1@GREASE,1"),
        "headers": {},
    }}
    with pytest.raises(AssertionError):
        _assert_http3_signature(actual, expected)


@pytest.mark.parametrize("headers", [
    {}, [], {"user-agent": "wrong"}, [{"name": "user-agent", "value": "wrong"}],
])
def test_http3_missing_or_wrong_header_is_rejected(profile, headers):
    expected = generator.render_http3_signature(profile["fingerprint"], 32)
    actual = {"http3": {
        "perk_text_normalized": "1:65536;7:100;GREASE|m,a,s,p|4:15728640;15:AUTO;12584:0x4f524947;GREASE|20,8",
        "headers": headers,
    }}
    with pytest.raises(AssertionError):
        _assert_http3_signature(actual, expected)


def test_captures_take_precedence(profile, tls_capture):
    captured = {"tls_client_hello": tls_capture, "http3": {"perk_text_normalized": "capture"}}
    profile["signature"] = copy.deepcopy(captured)
    signature = generator.render_signature(profile, "example", 32)["signature"]
    for key, value in captured.items():
        assert signature[key] == value


def test_no_http3_when_unavailable(profile):
    profile["fingerprint"]["http3_settings"] = ""
    signature = generator.render_signature(profile, "example", 32)["signature"]
    assert "http3" not in signature
    assert "tls_client_hello" in signature


def test_unknown_tls_value_is_rejected(profile):
    profile["fingerprint"]["tls_supported_groups"] = ["unknown"]
    with pytest.raises(ValueError, match="unsupported or missing tls_supported_groups"):
        generator.render_signature(profile, "example", 32)


def test_partial_tls_uses_capture_field_names(profile, tls_capture):
    expected = generator.render_tls_signature(profile["fingerprint"])
    actual = TLSClientHelloSignature.from_dict(tls_capture).to_dict()
    for extension in expected["extensions"]:
        captured = next(ext for ext in actual["extensions"] if ext["type"] == extension["type"])
        assert extension.keys() <= captured.keys()
    assert not {"record_version", "handshake_version", "session_id_length", "comp_methods"} & expected.keys()
    assert all("length" not in ext for ext in expected["extensions"])


def test_partial_tls_checks_explicit_capture_fields(profile, tls_capture):
    expected = generator.render_tls_signature(profile["fingerprint"])
    actual = TLSClientHelloSignature.from_dict(tls_capture)
    expected["session_id_length"] = 32
    expected["extensions"][0]["length"] = 8
    _assert_partial_tls_signature(actual, expected, True)
    expected["extensions"][0]["length"] = 10
    with pytest.raises(AssertionError, match="supported_groups.length"):
        _assert_partial_tls_signature(actual, expected, True)
    expected["extensions"][0]["length"] = 8
    expected["session_id_length"] = 0
    with pytest.raises(AssertionError, match="session_id_length"):
        _assert_partial_tls_signature(actual, expected, True)


@pytest.mark.parametrize("order,error", [
    ("", "tls_extension_order is required"),
    ("10-13-99999", "unsupported TLS extension ID"),
    ("10-13-27-27", "duplicate TLS extension"),
    ("10-13", "tls_cert_compression requires compress_certificate"),
])
def test_partial_tls_rejects_incomplete_extension_data(profile, order, error):
    profile["fingerprint"]["tls_extension_order"] = order
    with pytest.raises(ValueError, match=error):
        generator.render_tls_signature(profile["fingerprint"])


@pytest.mark.parametrize("prefix", ["", "profile,target\n", "\ufeffprofile,target\r\n"])
def test_csv_profiles(tmp_path, profile, prefix):
    path = tmp_path / "profiles.csv"
    path.write_text(prefix + '\n"example", alias_one\nexample,alias_two\n')
    assert generator.select_csv_profiles(path, [profile]) == [
        (profile, "alias_one"), (profile, "alias_two"),
    ]


@pytest.mark.parametrize("content,error", [
    ("profile,target\n", "no profile,target pairs"),
    ("missing,target\n", "unknown profile"),
    ("example,\n", "nonempty profile,target pair"),
    ("example,target,extra\n", "nonempty profile,target pair"),
    ("example,../escape\n", "invalid target name"),
    ("example,target\nexample,target\n", "duplicate target"),
])
def test_invalid_csv(tmp_path, profile, content, error):
    path = tmp_path / "profiles.csv"
    path.write_text(content)
    with pytest.raises(ValueError, match=error):
        generator.select_csv_profiles(path, [profile])


def test_csv_batch_cli(tmp_path, profile):
    profile["fingerprint"].update(http_version="v2", tls_version="1.2")
    second = copy.deepcopy(profile)
    second["name"] = "second"
    second["fingerprint"]["client_version"] = "2"
    source_json = tmp_path / "profiles.json"
    source_json.write_text(json.dumps([profile, second]))
    mapping = tmp_path / "profiles.csv"
    mapping.write_text("profile,target\nexample,zeta\nsecond,alpha\n")
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "impersonate.h").write_text("#define IMPERSONATE_MAX_HEADERS 32\n")
    source = lib / "impersonate.c"
    source.write_text('const struct impersonate_opts impersonations[] = {\n'
                      '  {\n    .target = "alpha",\n    .alias = "old",\n  },\n'
                      '  {\n    .target = "keep",\n  }\n};\n')
    command = [
        sys.executable, generator.__file__, str(source_json), "--csv", str(mapping),
        "--curl-chrome-dir", str(tmp_path), "--wrapper-dir", str(tmp_path / "bin"),
        "--windows-wrapper-dir", str(tmp_path / "win"),
        "--signatures-dir", str(tmp_path / "signatures"),
        "--targets-file", str(tmp_path / "targets.yaml"),
    ]

    def snapshot():
        return {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    before = snapshot()
    subprocess.run(command + ["--dry-run"], check=True, capture_output=True)
    assert snapshot() == before
    subprocess.run(command, check=True, capture_output=True)
    assert source.read_text().count('.target = "alpha"') == 1
    assert '.alias = "old"' not in source.read_text()
    assert source.read_text().index('"alpha"') < source.read_text().index('"keep"') < source.read_text().index('"zeta"')
    for target, version in (("alpha", "2"), ("zeta", "1")):
        assert (tmp_path / "bin" / f"curl_{target}").exists()
        assert (tmp_path / "win" / f"curl_{target}.bat").exists()
        signature = yaml.safe_load((tmp_path / "signatures" / f"{target}.yaml").read_text())
        assert signature["browser"]["target"] == target
        assert signature["browser"]["version"] == version
    assert len(yaml.safe_load((tmp_path / "targets.yaml").read_text())) == 4
    after = snapshot()
    subprocess.run(command, check=True, capture_output=True)
    assert snapshot() == after
    second["fingerprint"].update(client="chrome", quic_initial_packet_number=None)
    source_json.write_text(json.dumps([profile, second]))
    before = snapshot()
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1
    assert "second" in result.stderr and "quic_initial_packet_number" in result.stderr
    assert snapshot() == before

    mapping.write_text("example,zeta\nmissing,alpha\n")
    before = snapshot()
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1 and "unknown profile" in result.stderr
    assert snapshot() == before


@pytest.mark.parametrize("client", ["chrome", "edge", "firefox", "tor"])
def test_preset_header_case_keeps_protocol_signatures_lowercase(profile, client):
    fp = profile["fingerprint"]
    fp.update(client=client, http_version="v2", tls_version="1.2")
    fp["headers"] = {
        "user-agent": "Example UA", "accept": "text/html", "sec-fetch-site": "none",
        "te": "trailers", "sec-gpc": "1", "X-Custom-ID": "Keep Case", "cookie": "",
    }
    fp["header_order"] = "ACCEPT,user-agent,accept,sec-fetch-site,te,sec-gpc"
    preset = generator.render_preset(profile, "custom_alias", 32)
    assert '"Accept: text/html"' in preset
    assert '"User-Agent: Example UA"' in preset
    assert '"Sec-Fetch-Site: none"' in preset
    assert '"TE: trailers"' in preset
    assert '"Sec-GPC: 1"' in preset
    assert '"X-Custom-ID: Keep Case"' in preset
    assert preset.count('"Accept: text/html"') == 1
    assert preset.index('"Accept:') < preset.index('"User-Agent:')
    assert '"Cookie: "' not in preset
    signature = generator.render_signature(profile, "custom_alias", 32)["signature"]
    assert signature["http2"]["frames"][-1]["headers"] == [
        "accept: text/html", "user-agent: Example UA", "sec-fetch-site: none",
        "te: trailers", "sec-gpc: 1", "x-custom-id: Keep Case",
    ]
    assert signature["http3"]["headers"] == {"user-agent": "example-h3"}
    assert '.http3_headers = {\n      "user-agent: example-h3",' in preset


@pytest.mark.parametrize("client", ["chrome", "edge"])
def test_chromium_preset_keeps_client_hints_lowercase(profile, client):
    fp = profile["fingerprint"]
    fp.update(client=client, headers={
        "Sec-CH-UA": "Brands", "SEC-CH-UA-MOBILE": "?0",
        "sec-ch-ua-platform": "Windows", "upgrade-insecure-requests": "1",
    })
    assert generator.preset_headers(fp, 32) == [
        "sec-ch-ua: Brands", "sec-ch-ua-mobile: ?0",
        "sec-ch-ua-platform: Windows", "Upgrade-Insecure-Requests: 1",
    ]


NAVIGATION_ORDER = ("host,sec-ch-ua,sec-ch-ua-mobile,upgrade-insecure-requests,"
                    "user-agent,accept,sec-fetch-site,sec-fetch-dest,referer,"
                    "accept-encoding,cookie")
CHROME_REDIRECT_ORDER = ("host,upgrade-insecure-requests,user-agent,accept,"
                         "sec-fetch-site,sec-fetch-dest,sec-ch-ua,"
                         "sec-ch-ua-mobile,referer,accept-encoding,cookie")


@pytest.mark.parametrize("client,capture,expected", [
    ("chrome", {}, CHROME_REDIRECT_ORDER),
    ("Edge", {}, CHROME_REDIRECT_ORDER),
    ("chrome", {"redirect_header_order": "host,accept"}, "host,accept"),
    ("chrome", {"redirect_header_order": None}, None),
    ("firefox", {}, None),
    ("safari", {"redirect_header_order": "user-agent,accept"},
     "user-agent,accept"),
])
def test_http_header_order_redirected(profile, client, capture, expected):
    fp = profile["fingerprint"]
    fp.update(client=client, http_version="v2", tls_version="1.2",
              header_order=NAVIGATION_ORDER, split_cookies=True,
              form_boundary="webkit", **capture)
    original = copy.deepcopy(profile)
    preset = generator.render_preset(profile, "example", 32)
    if expected is None:
        assert "http_header_order_redirected" not in preset
    else:
        # Same position as the hand-written curl-chrome presets.
        assert ("    .split_cookies = true,\n"
                '    .http_header_order_redirected =\n'
                f'      "{expected}",\n'
                '    .form_boundary = "webkit",\n') in preset.replace('"\n      "', '')
    assert profile == original


def test_http_header_order_redirected_needs_navigation_order(profile):
    fp = profile["fingerprint"]
    fp.update(client="chrome", http_version="v2", tls_version="1.2")
    assert "http_header_order_redirected" not in generator.render_preset(
        profile, "example", 32)


@pytest.mark.parametrize("client", ["safari", "okhttp", "example"])
def test_other_clients_preserve_input_header_spelling(profile, client):
    fp = profile["fingerprint"]
    fp.update(client=client, headers={"user-agent": "UA", "Accept": "*/*"},
              header_order="accept,USER-AGENT")
    assert generator.preset_headers(fp, 32) == ["Accept: */*", "user-agent: UA"]
