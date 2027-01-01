import os
import sys
import json
import re
import random
import logging
import pathlib
import shutil
import socket
import subprocess
import tempfile
import itertools
import asyncio
import threading
import time
from collections.abc import AsyncIterator, Collection, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, TypedDict, cast

import yaml
import pytest
from th1.tls.parser import parse_pcap
from th1.tls.signature import TLSClientHelloSignature
from th1.http2.parser import parse_nghttpd_log
from th1.http2.signature import HTTP2Signature
import dpkt


class HTTP3Response(TypedDict):
    http3: dict[str, Any]
    tls: dict[str, Any]


class HTTP3Expected(TypedDict, total=False):
    perk_text_normalized: str
    settings: str
    pseudo_headers_order: str
    quic_transport_parameters: str
    headers: dict[str, str]
    ja3_text: str
    signature_algorithms: list[Any]


TransportParameters = dict[str, str | None]
BrowserSignatures = dict[str, dict[str, Any]]


@pytest.fixture
def browser_signatures() -> BrowserSignatures:
    docs = {}
    for path in pathlib.Path("signatures").glob("**/*.yaml"):
        with open(path, "r") as f:
            # Parse signatures.yaml database.
            for doc in yaml.safe_load_all(f.read()):
                if not doc:
                    continue
                browser = doc["browser"]
                key = f'{browser["name"]}_{browser["version"]}_{browser["os"]}'
                docs[key] = doc
                if browser.get("target"):
                    docs[browser["target"]] = doc
    return docs


"""
Test that the network signature of curl-impersonate is identical to that of
a real browser, by comparing with known signatures
"""

# When running curl use a specific range of local ports.
# This ensures we will capture the correct traffic in tcpdump.
LOCAL_PORTS = (50000, 50100)


# https://docs.github.com/en/actions/learn-github-actions/variables
logging.debug("$CI is: %s", os.getenv("CI"))
TEST_URLS = [
    "https://www.wikimedia.org",
    "https://www.wikipedia.org",
    "https://www.mozilla.org/en-US/",
    "https://www.apache.org",
    # "https://www.kernel.org",
    "https://git-scm.com",
]
# TEST_URLS = [
#     "https://tls.browserleaks.com/json",
#     "https://httpbin.org/ip",
# ]

# List of binaries and their expected signatures
CURL_BINARIES_AND_SIGNATURES = yaml.safe_load(open("./targets.yaml"))
HTTP3_CLIENTS = []
for path in pathlib.Path("signatures").glob("**/*.yaml"):
    for doc in yaml.safe_load_all(path.read_text()):
        if not doc or not doc.get("signature", {}).get("http3"):
            continue
        profile = doc["browser"].get("target")
        if not profile:
            continue
        HTTP3_CLIENTS.extend(
            [
                pytest.param(
                    f"curl_{profile}", None, None, profile, id=f"{profile}-wrapper"
                ),
                pytest.param(
                    "minicurl",
                    {},
                    "libcurl-impersonate",
                    profile,
                    id=f"{profile}-libcurl",
                ),
            ]
        )


@pytest.fixture
def socks5_udp_proxy(pytestconfig: pytest.Config) -> Iterator[str]:
    """Run a local SOCKS5 server with UDP ASSOCIATE support."""
    installed = os.path.join(pytestconfig.getoption("install_dir"), "bin", "socks5")
    socks5 = installed if os.access(installed, os.X_OK) else shutil.which("socks5")
    if not socks5:
        pytest.skip("socks5 test server is not installed")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(
            [socks5, "-a", f"127.0.0.1:{port}"],
            stdout=subprocess.DEVNULL,
            stderr=log,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                log.seek(0)
                stderr = log.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"socks5 test server exited early: {stderr}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            proc.terminate()
            proc.wait(timeout=5)
            raise RuntimeError("socks5 test server failed to start")

        try:
            yield f"127.0.0.1:{port}"
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


@pytest.fixture
def test_urls() -> list[str]:
    # Shuffle TEST_URLS randomly
    return random.sample(TEST_URLS, k=len(TEST_URLS))


@pytest.fixture
def tcpdump(pytestconfig: pytest.Config) -> Iterator[subprocess.Popen[bytes]]:
    """Initialize a sniffer to capture curl's traffic."""
    interface = pytestconfig.getoption("capture_interface")

    logging.debug(f"Running tcpdump on interface {interface}")

    p = subprocess.Popen(
        [
            "tcpdump",
            "-n",
            "-i",
            interface,
            "-s",
            "0",
            "-w",
            "-",
            "-U",  # Important, makes tcpdump unbuffered
            (
                f"(tcp src portrange {LOCAL_PORTS[0]}-{LOCAL_PORTS[1]}"
                f" and tcp dst port 443) or"
                f"(tcp dst portrange {LOCAL_PORTS[0]}-{LOCAL_PORTS[1]}"
                f" and tcp src port 443)"
            ),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    yield p

    p.terminate()
    p.wait(timeout=10)


async def _read_proc_output(
    proc: asyncio.subprocess.Process, timeout: int = 5
) -> bytes:
    """Read an async process' output until timeout is reached"""
    data = bytes()
    loop = asyncio.get_running_loop()
    start_time = loop.time()
    passed = loop.time() - start_time
    while passed < timeout:
        try:
            data += await asyncio.wait_for(
                cast(asyncio.StreamReader, proc.stdout).readline(),
                timeout=timeout - passed,
            )
        except asyncio.TimeoutError:
            pass
        passed = loop.time() - start_time
    return data


async def _wait_nghttpd(proc: asyncio.subprocess.Process) -> bool:
    """Wait for nghttpd to start listening on its designated port"""
    data = bytes()
    while data is not None:
        data = await cast(asyncio.StreamReader, proc.stdout).readline()
        if not data:
            # Process terminated
            return False

        line = data.decode("utf-8").rstrip()
        if "listen 127.0.0.1:8443" in line:
            return True

    return False


@pytest.fixture
async def nghttpd(tmp_path: pathlib.Path) -> AsyncIterator[asyncio.subprocess.Process]:
    """Initialize an HTTP/2 server.
    The returned object is an asyncio.subprocess.Process object,
    so async methods must be used with it.
    """
    logging.debug("Running nghttpd on :8443")

    # Launch nghttpd and wait for it to start listening.

    proc = await asyncio.create_subprocess_exec(
        "nghttpd",
        "-v",
        "-a", "127.0.0.1",
        "-d", str(tmp_path),
        "8443",
        "ssl/server.key",
        "ssl/server.crt",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        # Wait up to 3 seconds for nghttpd to start.
        # Otherwise fail.
        started = await asyncio.wait_for(_wait_nghttpd(proc), timeout=3)
        if not started:
            raise Exception("nghttpd failed to start")
    except asyncio.TimeoutError:
        raise Exception("nghttpd failed to start on time")

    yield proc

    proc.terminate()
    await proc.wait()


def _set_ld_preload(env_vars: dict[str, str], lib: str) -> None:
    if sys.platform.startswith("linux"):
        env_vars["LD_PRELOAD"] = lib + ".so"
    elif sys.platform.startswith("darwin"):
        env_vars["DYLD_INSERT_LIBRARIES"] = lib + ".dylib"


def _run_curl(
    curl_binary: str,
    env_vars: dict[str, str] | None,
    extra_args: list[str] | None,
    urls: list[str],
    output: str = "/dev/null",
) -> int:
    env = os.environ.copy()
    if env_vars:
        env.update(env_vars)

    logging.debug(f"Launching '{curl_binary}' to {urls}")
    if env_vars:
        logging.debug(
            "Environment variables: {}".format(
                " ".join([f"{k}={v}" for k, v in env_vars.items()])
            )
        )

    args = [
        curl_binary,
        "-o",
        output,
        "-o",
        output,
        "--local-port",
        f"{LOCAL_PORTS[0]}-{LOCAL_PORTS[1]}",
    ]
    if extra_args:
        args += extra_args
    args.extend(urls)
    logging.debug("runing curl with: %s", " ".join(args))

    curl = subprocess.Popen(args, env=env)
    return curl.wait(timeout=60)


def _assert_partial_tls_signature(
    sig: TLSClientHelloSignature, expected: dict[str, Any], allow_tls_permutation: bool
) -> None:
    """Compare supplied th1 fields with profile GREASE/resumption rules."""
    actual = sig.to_dict()
    ciphers = actual["ciphersuites"]
    if "grease" in expected:
        assert ("GREASE" in ciphers) == expected["grease"]
    actual["ciphersuites"] = [value for value in ciphers if value != "GREASE"]
    for key, value in expected.items():
        if key not in ("partial", "grease", "trust_anchors_permute", "extensions"):
            assert actual[key] == value, f"TLS {key}: {actual[key]!r} != {value!r}"

    # Match th1's treatment of resumption and ECH-dependent padding.
    ignored = {"GREASE", "pre_shared_key"}
    if any(ext["type"] == "encrypted_client_hello" for ext in actual["extensions"]):
        ignored.add("padding")
    actual_extensions = [ext for ext in actual["extensions"] if ext["type"] not in ignored]
    expected_extensions = [ext for ext in expected["extensions"] if ext["type"] not in ignored]
    actual_order = [ext["type"] for ext in actual_extensions]
    expected_order = [ext["type"] for ext in expected_extensions]
    if allow_tls_permutation:
        assert sorted(actual_order) == sorted(expected_order)
    else:
        assert actual_order == expected_order
    by_type = {ext["type"]: ext for ext in actual_extensions}
    for extension in expected_extensions:
        actual_extension = by_type[extension["type"]]
        for field, value in extension.items():
            observed = actual_extension[field]
            if field == "supported_groups":
                observed = [group for group in observed if group != "GREASE"]
            if field == "trust_anchor_ids" and expected.get("trust_anchors_permute", False):
                observed, value = sorted(observed), sorted(value)
            assert observed == value, (
                f"TLS {extension['type']}.{field}: {observed!r} != {value!r}"
            )


@pytest.mark.parametrize(
    "mode, host",
    [
        ("--location-safe", "127.0.0.1"),
        ("--location-safe", "0.0.0.0"),
        ("--location-safe", "[::1]"),
        ("--location-safe", "[::ffff:127.0.0.1]"),
        ("--location-safe", "[::ffff:7f00:1]"),
        ("--location-safe", "[::ffff:0:0]"),
        ("--location", "127.0.0.1"),
    ],
)
def test_redirect_policy(pytestconfig: pytest.Config, mode: str, host: str) -> None:
    if host.startswith("[") and not socket.has_ipv6:
        pytest.skip("IPv6 unavailable")
    binary = "curl-impersonate.exe" if sys.platform == "win32" else "curl-impersonate"
    curl = pathlib.Path(pytestconfig.getoption("install_dir")) / "bin" / binary
    requests: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append(self.path)
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", f"http://{host}:{port}/end")
            else:
                self.send_response(200)
            # Force a new connection even when the redirect uses the same host.
            self.send_header("Connection", "close")
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            result = subprocess.run(
                [
                    str(curl.resolve()), "--disable", "--noproxy", "*", mode,
                    "--max-time", "5", f"http://127.0.0.1:{port}/start",
                ],
                capture_output=True, text=True, timeout=10,
            )
        finally:
            server.shutdown()
            thread.join()

    if mode == "--location-safe":
        assert requests == ["/start"]
        assert result.returncode == 7, result.stderr
        assert "Redirect to internal IP" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert requests == ["/start", "/end"]


@pytest.mark.parametrize("profile", ["chrome152", "chrome152_macos", "chrome154"])
def test_tls_client_hello_smoke(
    pytestconfig: pytest.Config, browser_signatures: BrowserSignatures, profile: str
) -> None:
    """Check recent profiles over loopback without a packet sniffer."""
    binary = "curl-impersonate.exe" if sys.platform == "win32" else "curl-impersonate"
    curl_binary = pathlib.Path(pytestconfig.getoption("install_dir")) / "bin" / binary
    expected = browser_signatures[profile]["signature"]

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(10)
        port = server.getsockname()[1]
        # Keep a hostname in the URL so the ClientHello includes SNI.
        args = [
            str(curl_binary.resolve()),
            "--disable",
            "--impersonate", profile,
            "--noproxy", "*",
            "--resolve", f"fingerprint.test:{port}:127.0.0.1",
            "--connect-timeout", "5",
            "--max-time", "10",
            f"https://fingerprint.test:{port}/",
        ]
        with subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        ) as curl:
            try:
                conn, _ = server.accept()
                with conn:
                    conn.settimeout(5)
                    with conn.makefile("rb") as stream:
                        header = stream.read(5)
                        assert len(header) == 5, "Missing TLS record header"
                        length = int.from_bytes(header[3:5], "big")
                        body = stream.read(length)
                        assert len(body) == length, "Incomplete TLS ClientHello"
            finally:
                if curl.poll() is None:
                    curl.kill()
                _, stderr = curl.communicate(timeout=5)
                logging.debug("Loopback curl stderr: %s", stderr.decode(errors="replace"))

    # The server intentionally closes after ClientHello; no TLS handshake or
    # HTTP request completes, so curl's exit code isn't a success criterion.
    sig = TLSClientHelloSignature.from_bytes(header + body)
    _assert_partial_tls_signature(
        sig,
        expected["tls_client_hello"],
        expected.get("options", {}).get("tls_permute_extensions", False),
    )


@pytest.mark.parametrize(
    "curl_binary, env_vars, ld_preload, expected_signature",
    CURL_BINARIES_AND_SIGNATURES,
)
def test_tls_client_hello(
    pytestconfig: pytest.Config,
    tcpdump: subprocess.Popen[bytes],
    curl_binary: str,
    env_vars: dict[str, str] | None,
    ld_preload: str | None,
    browser_signatures: BrowserSignatures,
    expected_signature: str,
    test_urls: list[str],
) -> None:
    """
    Check that curl's TLS signature is identical to that of a
    real browser.

    Launches curl while sniffing its TLS traffic with tcpdump. Then
    extracts the Client Hello packet from the capture and compares its
    signature with the expected one defined in the YAML database.
    """
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", curl_binary
    )
    if ld_preload:
        # Injecting libcurl-impersonate with LD_PRELOAD is supported on
        # Linux only. On Mac there is DYLD_INSERT_LIBRARIES but it
        # requires more work to be functional.
        if not sys.platform.startswith("linux"):
            pytest.skip()

        _set_ld_preload(
            cast(dict[str, str], env_vars),
            os.path.join(pytestconfig.getoption("install_dir"), "lib", ld_preload),
        )

    test_urls = test_urls[0:2]
    ret = _run_curl(curl_binary, env_vars=env_vars, extra_args=None, urls=test_urls)
    assert ret == 0

    try:
        pcap, stderr = tcpdump.communicate(timeout=5)

        # If tcpdump finished running before timeout, it's likely it failed
        # with an error.
        assert tcpdump.returncode == 0, (
            f"tcpdump failed with error code {tcpdump.returncode}, "
            f"stderr: {stderr!r}"
        )
    except subprocess.TimeoutExpired:
        tcpdump.kill()
        pcap, stderr = tcpdump.communicate(timeout=3)

    assert len(pcap) > 0
    logging.debug(f"Captured pcap of length {len(pcap)} bytes")

    try:
        client_hellos = parse_pcap(pcap)
    except dpkt.NeedData:
        logging.error("DPKT does not support Chrome 124 yet.")
        return

    # A client hello message for each URL
    assert len(client_hellos) == len(test_urls)

    logging.debug(
        f"Found {len(client_hellos)} Client Hello messages, "
        f"comparing to signature '{expected_signature}'"
    )

    for client_hello in client_hellos:
        # sig = TLSClientHelloSignature.from_bytes(client_hello)
        sig = client_hello["signature"]
        expected = browser_signatures[expected_signature]["signature"]["tls_client_hello"]

        allow_tls_permutation = (
            browser_signatures[expected_signature]["signature"]
            .get("options", {})
            .get("tls_permute_extensions", False)
        )

        if expected.get("partial"):
            _assert_partial_tls_signature(sig, expected, allow_tls_permutation)
        else:
            expected_sig = TLSClientHelloSignature.from_dict(expected)
            equals, reason = expected_sig.equals(sig, allow_tls_permutation)
            assert equals, reason


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "curl_binary, env_vars, ld_preload, expected_signature",
    CURL_BINARIES_AND_SIGNATURES,
)
async def test_http2_headers(
    pytestconfig: pytest.Config,
    nghttpd: asyncio.subprocess.Process,
    curl_binary: str,
    env_vars: dict[str, str] | None,
    ld_preload: str | None,
    browser_signatures: BrowserSignatures,
    expected_signature: str,
) -> None:
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", curl_binary
    )
    if ld_preload:
        # Injecting libcurl-impersonate with LD_PRELOAD is supported on
        # Linux only. On Mac there is DYLD_INSERT_LIBRARIES but it
        # requires more work to be functional.
        if not sys.platform.startswith("linux"):
            pytest.skip()

        _set_ld_preload(
            cast(dict[str, str], env_vars),
            os.path.join(pytestconfig.getoption("install_dir"), "lib", ld_preload),
        )

    ret = _run_curl(
        curl_binary,
        env_vars=env_vars,
        extra_args=["-k"],
        urls=["https://localhost:8443"],
    )
    assert ret == 0

    output = await _read_proc_output(nghttpd, timeout=2)

    assert len(output) > 0
    sig = parse_nghttpd_log(output)

    logging.debug(f"Received {len(sig.frames)} HTTP/2 frames")

    expected_sig = HTTP2Signature.from_dict(
        browser_signatures[expected_signature]["signature"]["http2"]
    )

    equals, msg = sig.equals(expected_sig)
    assert equals, msg


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "wrapper, options, first, increment, priority",
    [
        ("curl_firefox147", [], 3, 12451840, b"weight=42, exclusive=0"),
        ("curl_firefox133", ["--http2-settings", "2:0;4:32768"],
         3, 12550144, b"weight=42, exclusive=0"),
        ("curl_firefox133", ["--http2-streams", "0"],
         1, 0, b"weight=42, exclusive=0"),
        ("curl_firefox133", ["--http2-streams", "5:131072", "--http2-no-priority"],
         5, 0, None),
        ("curl_chrome154", [], 1, 0, b"weight=256, exclusive=1"),
    ],
)
async def test_http2_streams(
    pytestconfig: pytest.Config,
    nghttpd: asyncio.subprocess.Process,
    wrapper: str,
    options: list[str],
    first: int,
    increment: int,
    priority: bytes | None,
) -> None:
    """The initial ID applies once and the window applies to each request."""
    binary = os.path.join(pytestconfig.getoption("install_dir"), "bin", wrapper)
    url = "https://localhost:8443"
    assert _run_curl(binary, None, ["-k", *options], [url, url]) == 0
    output = await _read_proc_output(nghttpd, timeout=2)

    # th1 stops at the first request. Check both requests in the server log.
    frames = re.findall(
        rb"recv (HEADERS|WINDOW_UPDATE|PRIORITY) frame .*stream_id=(\d+)>", output
    )
    expected = [(b"WINDOW_UPDATE", b"0")]
    for stream_id in (first, first + 2):
        expected.append((b"HEADERS", str(stream_id).encode()))
        if increment:
            expected.append((b"WINDOW_UPDATE", str(stream_id).encode()))
    assert frames == expected
    if increment:
        assert output.count(f"window_size_increment={increment})".encode()) == 2

    # Newer nghttpd versions opt out of legacy priority after the first request.
    _, initial, reused = output.split(b"recv HEADERS frame")
    if priority is None:
        assert b"dep_stream_id=" not in output
    else:
        assert priority in initial
        if b"SETTINGS_NO_RFC7540_PRIORITIES(0x09):1" in output:
            assert b"dep_stream_id=" not in reused
        else:
            assert priority in reused


def _http3_transport_parameters(
    text: str, auto_ids: Collection[str] = ()
) -> TransportParameters:
    """Normalize option values for comparison with the endpoint's normalized Perk."""
    result: TransportParameters = {}
    for item in text.split(";"):
        key, separator, value = item.partition(":")
        if value.startswith("0x"):
            value = value[2:]
        if key in auto_ids and value:
            value = "AUTO"
        if key in ("17", "16741339") and "@" in value:
            # Perk normalizes available-version order for version_information
            # and its draft ID. Sort labels on both sides: random GREASE wire
            # values are unavailable here. Keep the chosen version and counts.
            chosen, available = value.split("@", 1)
            value = f"{chosen}@{','.join(sorted(available.split(',')))}"
        result[key] = value if separator else None
    return result


def _assert_http3_signature(response: HTTP3Response, expected: HTTP3Expected) -> None:
    actual = response["http3"]
    if "perk_text_normalized" in expected:
        assert actual["perk_text_normalized"] == expected["perk_text_normalized"]
    else:
        # The endpoint may append fields absent from option-derived expectations.
        parts = actual["perk_text_normalized"].split("|", 3)
        assert len(parts) >= 3, "HTTP/3 fingerprint must contain settings, order and transport parameters"
        settings, order, transport = parts[:3]
        assert settings == expected["settings"]
        assert order.replace(",", "") == expected["pseudo_headers_order"]
        parameters = _http3_transport_parameters(expected["quic_transport_parameters"])
        auto_ids = {key for key, value in parameters.items() if value == "AUTO"}
        assert _http3_transport_parameters(transport, auto_ids) == parameters

    # Current API responses use name/value records; older captures use a map.
    actual_headers = actual["headers"]
    if isinstance(actual_headers, list):
        actual_headers = {header["name"]: header["value"] for header in actual_headers}
    for name, value in expected["headers"].items():
        observed = actual_headers.get(name)
        assert observed == value, f"HTTP/3 header {name}: {observed!r} != {value!r}"

    # Option-only profiles do not contain a complete QUIC TLS capture.
    if "ja3_text" in expected:
        assert response["tls"]["ja3"]["text"] == expected["ja3_text"]
    if "signature_algorithms" in expected:
        signature_algorithms = next(
            extension
            for extension in response["tls"]["extensions"]
            if extension["name"] == "signature_algorithms"
        )
        assert signature_algorithms["data"]["algorithms"] == expected[
            "signature_algorithms"
        ]


@pytest.mark.parametrize("profile, override, expected", [
    ("chrome150", None, 1),
    ("firefox147", None, -1),
    ("chrome150", 0, 0),
    ("chrome150", -1, -1),
    ("chrome150", 7, 7),
])
def test_http3_initial_packet_number(
    pytestconfig: pytest.Config, tmp_path: pathlib.Path,
    profile: str, override: int | None, expected: int,
) -> None:
    """Check the first outgoing QUIC Initial without a remote HTTP/3 server."""
    binary = "curl-impersonate.exe" if sys.platform == "win32" else "curl-impersonate"
    curl = pathlib.Path(pytestconfig.getoption("install_dir")) / "bin" / binary
    args = [
        str(curl.resolve()), "--disable", "--noproxy", "*", "--http3-only",
        "--impersonate", profile,
    ]
    if override is not None:
        args.extend(["--quic-initial-packet-number", str(override)])

    # The socket never replies. Only the first outgoing packet matters.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        result = subprocess.run(
            [*args, "--max-time", "0.5", f"https://127.0.0.1:{port}/"],
            env={**os.environ, "QLOGDIR": str(tmp_path)},
            capture_output=True, text=True, timeout=5,
        )

    # ngtcp2 writes JSON sequences. An empty source CID yields ".sqlog".
    for path in tmp_path.glob("*.sqlog"):
        for record in path.read_bytes().split(b"\x1e"):
            if not record.strip():
                continue
            event = json.loads(record)
            if event.get("name") == "transport:packet_sent":
                header = event["data"]["header"]
                assert header["packet_type"] == "initial"
                number = header["packet_number"]
                if expected == -1:
                    assert 1 <= number <= 1024
                else:
                    assert number == expected
                return
    pytest.fail(f"No outgoing QUIC packet in qlog: {result.stderr}")


@pytest.mark.parametrize(
    "curl_binary, env_vars, ld_preload, profile", HTTP3_CLIENTS
)
def test_http3_fingerprint(
    pytestconfig: pytest.Config,
    browser_signatures: BrowserSignatures,
    curl_binary: str,
    env_vars: dict[str, str] | None,
    ld_preload: str | None,
    profile: str,
) -> None:
    """Compare stable HTTP/3, QUIC, and QUIC TLS fingerprint fields."""
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", curl_binary
    )
    expected = browser_signatures[profile]["signature"]["http3"]
    env_vars = dict(env_vars or {})
    if ld_preload:
        if not sys.platform.startswith("linux"):
            pytest.skip()
        env_vars["CURL_IMPERSONATE"] = profile
        _set_ld_preload(
            env_vars,
            os.path.join(pytestconfig.getoption("install_dir"), "lib", ld_preload),
        )

    with tempfile.TemporaryDirectory() as tmpdir:
        output = os.path.join(tmpdir, "fingerprint.json")
        for attempt in range(2):
            ret = _run_curl(
                curl_binary,
                env_vars=env_vars,
                extra_args=["--http3-only"],
                urls=["https://fp.impersonate.pro/api/http3"],
                output=output,
            )
            if ret == 0:
                break
            logging.warning("HTTP/3 fingerprint attempt %d failed", attempt + 1)
        assert ret == 0

        with open(output, "r") as f:
            response = json.load(f)

    assert "http3" in response, response.get("info", response)
    _assert_http3_signature(response, expected)


@pytest.mark.parametrize(
    "profile, extra_args, expected",
    [
        pytest.param("chrome150", [], range(1, 2), id="chrome150"),
        pytest.param("firefox147", [], range(1, 1025), id="firefox147"),
        pytest.param(
            "chrome150",
            ["--quic-initial-packet-number", "7"],
            range(7, 8),
            id="chrome150-option",
        ),
    ],
)
def test_http3_initial_packet_number(
    pytestconfig: pytest.Config,
    profile: str,
    extra_args: list[str],
    expected: range,
) -> None:
    """The profile's QUIC initial packet number applies unless the option is given."""
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", "curl-impersonate"
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        output = os.path.join(tmpdir, "fingerprint.json")
        for attempt in range(2):
            ret = _run_curl(
                curl_binary,
                env_vars=None,
                extra_args=["--impersonate", profile, "--http3-only", *extra_args],
                urls=["https://fp.impersonate.pro/api/http3"],
                output=output,
            )
            if ret == 0:
                break
            logging.warning("HTTP/3 packet number attempt %d failed", attempt + 1)
        assert ret == 0

        with open(output, "r") as f:
            response = json.load(f)

    assert "quic" in response, response.get("info", response)
    assert response["quic"]["initial_packet_number"] in expected


def _qlog_sent_packets(qlog_dir: str) -> list[tuple[str, int]]:
    """Return (packet type, packet number) of the packets a qlog says were sent."""
    packets = []
    for name in sorted(os.listdir(qlog_dir)):
        with open(os.path.join(qlog_dir, name), "r") as f:
            # JSON-SEQ: one record per line, each led by a record separator.
            for line in f:
                line = line.strip("\x1e\r\n ")
                if not line:
                    continue
                event = json.loads(line)
                if event.get("name") == "transport:packet_sent":
                    header = event["data"]["header"]
                    packets.append((header["packet_type"], header["packet_number"]))
    return packets


def test_http3_shared_packet_number(pytestconfig: pytest.Config) -> None:
    """Chrome numbers Initial, Handshake and 1-RTT packets from one counter."""
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", "curl-impersonate"
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        for attempt in range(2):
            ret = _run_curl(
                curl_binary,
                env_vars={"QLOGDIR": tmpdir},
                extra_args=["--impersonate", "chrome150", "--http3-only"],
                urls=["https://fp.impersonate.pro/api/http3"],
            )
            if ret == 0:
                break
            logging.warning("HTTP/3 qlog attempt %d failed", attempt + 1)
        assert ret == 0
        packets = _qlog_sent_packets(tmpdir)

    logging.debug("Packets sent: %s", packets)
    assert {"initial", "handshake", "1RTT"} <= {kind for kind, _ in packets}
    numbers = [number for _, number in packets]
    assert numbers[0] == 1
    assert numbers == sorted(set(numbers)), packets


@pytest.mark.parametrize("proxy_scheme", ["socks5", "socks5h"])
@pytest.mark.parametrize("http3_option", ["--http3", "--http3-only"])
def test_http3_through_socks_udp_proxy(
    pytestconfig: pytest.Config,
    socks5_udp_proxy: str,
    proxy_scheme: str,
    http3_option: str,
) -> None:
    """HTTP/3 must use SOCKS5 UDP ASSOCIATE for proxied QUIC traffic."""
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", "curl-impersonate"
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        output = os.path.join(tmpdir, "fingerprint.json")
        proxy_used = os.path.join(tmpdir, "proxy-used.txt")
        for attempt in range(2):
            ret = _run_curl(
                curl_binary,
                env_vars=None,
                extra_args=[
                    "--impersonate",
                    "chrome146",
                    http3_option,
                    "--proxy",
                    f"{proxy_scheme}://{socks5_udp_proxy}",
                    "--noproxy",
                    "",
                    "--write-out",
                    f"%output{{{proxy_used}}}%{{proxy_used}}",
                ],
                urls=["https://fp.impersonate.pro/api/http3"],
                output=output,
            )
            if ret == 0:
                break
            logging.warning(
                "HTTP/3 (%s) through %s proxy attempt %d failed",
                http3_option,
                proxy_scheme,
                attempt + 1,
            )
        assert ret == 0

        with open(output, "r") as f:
            response = json.load(f)
        with open(proxy_used, "r") as f:
            assert f.read() == "1"

    assert "http3" in response, response.get("info", response)


@pytest.mark.parametrize(
    "curl_binary, env_vars, ld_preload, profile", HTTP3_CLIENTS
)
async def test_http3_fallback_to_http2(
    pytestconfig: pytest.Config,
    nghttpd: asyncio.subprocess.Process,
    browser_signatures: BrowserSignatures,
    curl_binary: str,
    env_vars: dict[str, str] | None,
    ld_preload: str | None,
    profile: str,
) -> None:
    """HTTP/3 preferred mode must retain the profile when falling back to H2."""
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", curl_binary
    )
    env_vars = dict(env_vars or {})
    if ld_preload:
        if not sys.platform.startswith("linux"):
            pytest.skip()
        env_vars["CURL_IMPERSONATE"] = profile
        _set_ld_preload(
            env_vars,
            os.path.join(pytestconfig.getoption("install_dir"), "lib", ld_preload),
        )
    ret = _run_curl(
        curl_binary,
        env_vars=env_vars,
        extra_args=["--http3", "-k"],
        urls=["https://localhost:8443"],
    )
    assert ret == 0

    output = await _read_proc_output(nghttpd, timeout=2)
    assert len(output) > 0

    actual = parse_nghttpd_log(output)
    expected = HTTP2Signature.from_dict(
        browser_signatures[profile]["signature"]["http2"]
    )
    equals, msg = actual.equals(expected)
    assert equals, msg



@pytest.mark.parametrize(
    "curl_binary, env_vars, ld_preload",
    [
        (
            "minicurl",
            {"CURL_IMPERSONATE": "chrome101", "CURL_IMPERSONATE_HEADERS": "no"},
            "libcurl-impersonate",
        ),
    ],
)
async def test_no_builtin_headers(
    pytestconfig: pytest.Config,
    nghttpd: asyncio.subprocess.Process,
    curl_binary: str,
    env_vars: dict[str, str],
    ld_preload: str,
) -> None:
    """
    Ensure the built-in headers of libcurl-impersonate are not added when
    the CURL_IMPERSONATE_HEADERS environment variable is set to "no".
    """
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", curl_binary
    )

    if not sys.platform.startswith("linux"):
        pytest.skip()

    _set_ld_preload(
        env_vars,
        os.path.join(pytestconfig.getoption("install_dir"), "lib", ld_preload),
    )

    # Use some custom headers with a specific order.
    # We will test that the headers are sent in the exact given order, as
    # it is important for users to be able to control the exact headers
    # content and order.
    headers = [
        "X-Hello: World",
        "Accept: application/json",
        "X-Goodbye: World",
        "Accept-Encoding: deflate, gzip, br" "X-Foo: Bar",
        "User-Agent: curl-impersonate",
    ]
    header_args = list(itertools.chain(*[["-H", header] for header in headers]))

    ret = _run_curl(
        curl_binary,
        env_vars=env_vars,
        extra_args=["-k"] + header_args,
        urls=["https://localhost:8443"],
    )
    assert ret == 0

    output = await _read_proc_output(nghttpd, timeout=5)

    assert len(output) > 0
    sig = parse_nghttpd_log(output)
    for frame in sig.frames:
        if frame.frame_type == "HEADERS":
            headers_frame = frame
    for i, header in enumerate(headers_frame.headers):
        assert header.lower() == headers[i].lower()


@pytest.mark.parametrize(
    "curl_binary, env_vars, ld_preload",
    [
        (
            "minicurl",
            {"CURL_IMPERSONATE": "chrome101"},
            "libcurl-impersonate",
        ),
        (
            "minicurl",
            {"CURL_IMPERSONATE": "chrome101", "CURL_IMPERSONATE_HEADERS": "no"},
            "libcurl-impersonate",
        ),
    ],
)
async def test_user_agent(
    pytestconfig: pytest.Config,
    nghttpd: asyncio.subprocess.Process,
    curl_binary: str,
    env_vars: dict[str, str],
    ld_preload: str,
) -> None:
    """
    Ensure that any user-agent set with CURLOPT_HTTPHEADER will override
    the one set by libcurl-impersonate.
    """
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", curl_binary
    )

    if not sys.platform.startswith("linux"):
        pytest.skip()

    _set_ld_preload(
        env_vars,
        os.path.join(pytestconfig.getoption("install_dir"), "lib", ld_preload),
    )

    user_agent = "My-User-Agent"

    ret = _run_curl(
        curl_binary,
        env_vars=env_vars,
        extra_args=["-k", "-H", f"User-Agent: {user_agent}"],
        urls=["https://localhost:8443"],
    )
    assert ret == 0

    output = await _read_proc_output(nghttpd, timeout=5)

    assert len(output) > 0

    sig = parse_nghttpd_log(output)
    for frame in sig.frames:
        if frame.frame_type == "HEADERS":
            headers_frame = frame
    assert any(
        [header.lower().startswith("user-agent:") for header in headers_frame.headers]
    )

    for header in headers_frame.headers:
        if header.lower().startswith("user-agent:"):
            assert header[len("user-agent:") :].strip() == user_agent


@pytest.mark.parametrize(
    "curl_binary, env_vars, ld_preload",
    [
        (
            "minicurl",
            {"CURL_IMPERSONATE": "chrome101"},
            "libcurl-impersonate",
        ),
        (
            "minicurl",
            {"CURL_IMPERSONATE": "chrome101", "CURL_IMPERSONATE_HEADERS": "no"},
            "libcurl-impersonate",
        ),
    ],
)
async def test_user_agent_curlopt_useragent(
    pytestconfig: pytest.Config,
    nghttpd: asyncio.subprocess.Process,
    curl_binary: str,
    env_vars: dict[str, str],
    ld_preload: str,
) -> None:
    """
    Ensure that any user-agent set with CURLOPT_USERAGENT will override
    the one set by libcurl-impersonate. See:
    https://github.com/lwthiker/curl-impersonate/issues/51
    """
    curl_binary = os.path.join(
        pytestconfig.getoption("install_dir"), "bin", curl_binary
    )

    if not sys.platform.startswith("linux"):
        pytest.skip()

    _set_ld_preload(
        env_vars,
        os.path.join(pytestconfig.getoption("install_dir"), "lib", ld_preload),
    )

    user_agent = "My-User-Agent"

    ret = _run_curl(
        curl_binary,
        env_vars=env_vars,
        extra_args=["-k", "-A", user_agent],
        urls=["https://localhost:8443"],
    )
    assert ret == 0

    output = await _read_proc_output(nghttpd, timeout=5)

    assert len(output) > 0

    sig = parse_nghttpd_log(output)
    for frame in sig.frames:
        if frame.frame_type == "HEADERS":
            headers_frame = frame
    headers = headers_frame.headers
    assert any([header.lower().startswith("user-agent:") for header in headers])

    for header in headers:
        if header.lower().startswith("user-agent:"):
            assert header[len("user-agent:") :].strip() == user_agent
