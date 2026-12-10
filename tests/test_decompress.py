"""Exercise every installed decoder through the same API and decoding loop."""

from contextlib import contextmanager
import ctypes as C
from pathlib import Path
import sys

import pytest


class Input(C.Structure):
    _fields_ = [('src', C.c_void_p), ('size', C.c_size_t), ('pos', C.c_size_t)]


class Output(C.Structure):
    _fields_ = [('dst', C.c_void_p), ('size', C.c_size_t), ('pos', C.c_size_t)]


ERROR, DONE, NEED_INPUT, NEED_OUTPUT = range(4)
PLAIN = b'streaming response body.' * 32
# Fixed fixtures: zlib level 6, ZSTD_compress level 3, Brotli quality 5/lgwin 22.
# No Python compression modules are used to generate data at test runtime.
GZIP = bytes.fromhex(
    '1f8b08000000000000132b2e294a4dcccdcc4b57284a2d2ec8cf2b4e5548ca4fa9d42b'
    '1e151f151f01e20042e25ba300030000')
DEFLATE = bytes.fromhex(
    '789c2b2e294a4dcccdcc4b57284a2d2ec8cf2b4e5548ca4fa9d42b1e151f151f01e200268f2ab0')
RAW = bytes.fromhex('2b2e294a4dcccdcc4b57284a2d2ec8cf2b4e5548ca4fa9d42b1e151f151f01e200')
BROTLI = bytes.fromhex('1bff0200c429471a500aadad259d9f8498525b5599bd2e38260a3a3f0d')
ZSTD = bytes.fromhex(
    '28b52ffd600002050100c073747265616d696e6720726573706f6e736520626f64792e'
    '010094db6a8e01')
CODECS = [
    pytest.param(1, GZIP, bytes.fromhex('1f8b080000000000001303000000000000000000'),
                 b'invalid', id='gzip'),
    pytest.param(2, DEFLATE, bytes.fromhex('789c030000000001'), b'invalid', id='deflate'),
    pytest.param(3, RAW, bytes.fromhex('0300'), b'\x07', id='raw-deflate'),
    pytest.param(4, BROTLI, b'\x3b', b'\x11', id='brotli'),
    pytest.param(5, ZSTD, bytes.fromhex('28b52ffd2000010000'), b'invalid', id='zstd'),
]


@pytest.fixture(scope='module')
def library(request):
    prefix = Path(request.config.getoption('--install-dir'))
    suffix = ('dll' if sys.platform == 'win32' else
              'dylib' if sys.platform == 'darwin' else 'so')
    lib = C.CDLL(str(prefix / 'lib' / ('libcurl-impersonate.' + suffix)))
    signatures = {
        'create': (C.c_void_p, [C.c_int]),
        'free': (None, [C.c_void_p]),
        'stream': (C.c_int, [C.c_void_p, C.POINTER(Output), C.POINTER(Input)]),
        'error': (C.c_char_p, [C.c_void_p]),
    }
    for name, (restype, argtypes) in signatures.items():
        function = getattr(lib, 'curl_decompress_' + name)
        function.restype, function.argtypes = restype, argtypes
    return lib


@contextmanager
def decoder(lib, encoding):
    handle = lib.curl_decompress_create(encoding)
    assert handle
    try:
        assert lib.curl_decompress_error(handle) is None
        yield handle
    finally:
        lib.curl_decompress_free(handle)


def decode_member(lib, handle, data, chunk_size, output_size):
    """One common loop: no codec-specific buffer or status handling."""
    decoded = bytearray()
    for offset in range(0, len(data), chunk_size):
        chunk = data[offset:offset + chunk_size]
        storage = C.create_string_buffer(b'prefix' + chunk)
        source = Input(C.addressof(storage), 6 + len(chunk), 6)
        for _ in range(10000):
            # Nonzero positions and guard bytes check offset/bounds handling.
            buffer = C.create_string_buffer(b'guard' + b'\x00' * output_size + b'end')
            output = Output(C.addressof(buffer), 5 + output_size, 5)
            previous = source.pos
            result = lib.curl_decompress_stream(handle, C.byref(output), C.byref(source))
            assert previous <= source.pos <= source.size
            assert 5 <= output.pos <= output.size
            assert buffer.raw[:5] == b'guard'
            assert buffer.raw[output.size:output.size + 3] == b'end'
            decoded.extend(buffer.raw[5:output.pos])
            consumed = offset + source.pos - 6
            if result in (ERROR, DONE):
                return bytes(decoded), result, consumed
            assert lib.curl_decompress_error(handle) is None
            if result == NEED_INPUT:
                assert source.pos == source.size
                break
            assert result == NEED_OUTPUT
            assert output.pos == output.size
            # Retain unconsumed input, including empty input while draining.
        else:
            pytest.fail('decoder did not make progress')
    return bytes(decoded), result, len(data)


@pytest.mark.parametrize('encoding, data, empty, bad', CODECS)
@pytest.mark.parametrize('chunk_size, output_size', [(1, 1), (3, 7), (4096, 4096)])
def test_streaming_and_trailing_bytes(library, encoding, data, empty, bad,
                                      chunk_size, output_size):
    with decoder(library, encoding) as handle:
        decoded, result, consumed = decode_member(
            library, handle, data + b'trailing', chunk_size, output_size)
        assert (decoded, result, consumed) == (PLAIN, DONE, len(data))
        # DONE is terminal for every codec and does not consume trailing input.
        assert decode_member(library, handle, b'trailing', 8, 8) == (b'', DONE, 0)
        assert library.curl_decompress_error(handle) is None


@pytest.mark.parametrize('encoding, data, empty, bad', CODECS)
def test_empty_frame(library, encoding, data, empty, bad):
    with decoder(library, encoding) as handle:
        assert decode_member(library, handle, empty, 1, 1) == (b'', DONE, len(empty))


@pytest.mark.parametrize('encoding, data, empty, bad', CODECS)
def test_truncation(library, encoding, data, empty, bad):
    with decoder(library, encoding) as handle:
        _, result, consumed = decode_member(library, handle, data[:-1], 3, 7)
        assert (result, consumed) == (NEED_INPUT, len(data) - 1)
        # At HTTP EOF this status signals truncation, rather than completion.
        assert library.curl_decompress_error(handle) is None


@pytest.mark.parametrize('encoding, data, empty, bad', CODECS)
def test_errors_are_terminal(library, encoding, data, empty, bad):
    with decoder(library, encoding) as handle:
        _, result, _ = decode_member(library, handle, bad, 1, 7)
        assert result == ERROR
        error = library.curl_decompress_error(handle)
        assert error
        assert decode_member(library, handle, data, 4096, 4096) == (b'', ERROR, 0)
        assert library.curl_decompress_error(handle) == error


@pytest.mark.parametrize('encoding, data, empty, bad', CODECS)
def test_empty_buffers(library, encoding, data, empty, bad):
    with decoder(library, encoding) as handle:
        source = Input(None, 0, 0)
        output = Output(None, 0, 0)
        assert library.curl_decompress_stream(handle, C.byref(output), C.byref(source)) == NEED_OUTPUT
        buffer = C.create_string_buffer(32)
        output = Output(C.addressof(buffer), 32, 0)
        assert library.curl_decompress_stream(handle, C.byref(output), C.byref(source)) == NEED_INPUT
        assert output.pos == 0
        storage = C.create_string_buffer(data)
        source = Input(C.addressof(storage), len(data), 0)
        output = Output(None, 0, 0)
        assert library.curl_decompress_stream(handle, C.byref(output), C.byref(source)) == NEED_OUTPUT
        assert source.pos == 0
        assert decode_member(library, handle, data, 3, 7) == (PLAIN, DONE, len(data))


@pytest.mark.parametrize('encoding, data', [(1, GZIP), (5, ZSTD)], ids=['gzip', 'zstd'])
@pytest.mark.parametrize('chunk_size', [1, 4096])
def test_concatenated_members(library, encoding, data, chunk_size):
    combined = data + data
    decoded = bytearray()
    offset = 0
    while offset < len(combined):
        with decoder(library, encoding) as handle:
            output, result, consumed = decode_member(
                library, handle, combined[offset:], chunk_size, 7)
            assert result == DONE and consumed > 0
            decoded.extend(output)
            offset += consumed
    assert decoded == PLAIN * 2


def test_zstd_skippable_frame(library):
    data = bytes.fromhex('502a4d1803000000') + b'abc'
    with decoder(library, 5) as handle:
        assert decode_member(library, handle, data + ZSTD, 4096, 7) == (b'', DONE, len(data))


@pytest.mark.parametrize('encoding, data, index', [(1, GZIP, -8), (2, DEFLATE, -1)])
def test_checksum_errors(library, encoding, data, index):
    corrupted = bytearray(data)
    corrupted[index] ^= 1
    with decoder(library, encoding) as handle:
        _, result, _ = decode_member(library, handle, bytes(corrupted), 3, 7)
        assert result == ERROR
        assert library.curl_decompress_error(handle)


@pytest.mark.parametrize('invalid', ['input-pos', 'output-pos', 'input-null', 'output-null'])
def test_invalid_buffers(library, invalid):
    with decoder(library, 1) as handle:
        source, output = Input(None, 0, 0), Output(None, 0, 0)
        if invalid == 'input-pos':
            source.pos = 1
        elif invalid == 'output-pos':
            output.pos = 1
        elif invalid == 'input-null':
            source.size = 1
        else:
            output.size = 1
        assert library.curl_decompress_stream(handle, C.byref(output), C.byref(source)) == ERROR
        assert library.curl_decompress_error(handle)


def test_invalid_encoding_and_null_handle(library):
    for encoding in (-1, 0, 6, 999):
        assert library.curl_decompress_create(encoding) is None
    library.curl_decompress_free(None)
    assert library.curl_decompress_stream(None, None, None) == ERROR
    assert library.curl_decompress_error(None)
