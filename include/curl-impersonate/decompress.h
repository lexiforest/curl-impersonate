#ifndef CURL_IMPERSONATE_DECOMPRESS_H
#define CURL_IMPERSONATE_DECOMPRESS_H

#include <stddef.h>

/* Streaming HTTP content decoders backed by curl's bundled dependencies.
 * No dependency headers or concrete decoder structures are needed by callers.
 * Define CURL_DECOMPRESS_STATIC when linking the static curl archive.
 */
#if defined(CURL_DECOMPRESS_STATIC)
#define CURL_DECOMPRESS_EXPORT
#elif defined(_WIN32)
#if defined(CURL_DECOMPRESS_IMPLEMENTATION)
#define CURL_DECOMPRESS_EXPORT __declspec(dllexport)
#else
#define CURL_DECOMPRESS_EXPORT __declspec(dllimport)
#endif
#else
#define CURL_DECOMPRESS_EXPORT __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef struct curl_decompress CURL_DECOMPRESS;

enum {
  CURL_DECOMPRESS_GZIP = 1,
  CURL_DECOMPRESS_DEFLATE = 2,     /* zlib-wrapped DEFLATE */
  CURL_DECOMPRESS_RAW_DEFLATE = 3,
  CURL_DECOMPRESS_BROTLI = 4,
  CURL_DECOMPRESS_ZSTD = 5
};

enum {
  CURL_DECOMPRESS_ERROR = 0,
  CURL_DECOMPRESS_DONE = 1,
  CURL_DECOMPRESS_NEEDS_MORE_INPUT = 2,
  CURL_DECOMPRESS_NEEDS_MORE_OUTPUT = 3
};

/* Buffers belong to the caller and are borrowed only during a stream call.
 * Positions must be <= size; data pointers may be NULL only when size is zero.
 * Input and output storage must not overlap.
 */
typedef struct {
  const void *src;
  size_t size;
  size_t pos;
} CURL_DECOMPRESS_IN_BUFFER;

typedef struct {
  void *dst;
  size_t size;
  size_t pos;
} CURL_DECOMPRESS_OUT_BUFFER;

/* Creates an initialized decoder for one stream/frame/member. Returns NULL on
 * allocation/initialization failure or an unsupported encoding. A handle must
 * only be used by one thread at a time and freed by this library.
 */
CURL_DECOMPRESS_EXPORT CURL_DECOMPRESS *curl_decompress_create(int encoding);
/* Accepts NULL. */
CURL_DECOMPRESS_EXPORT void curl_decompress_free(CURL_DECOMPRESS *decoder);

/* Updates both positions by the bytes consumed/produced. Returns a common
 * CURL_DECOMPRESS_* status for every encoding:
 *
 * NEEDS_MORE_INPUT: all supplied input was consumed; supply another chunk.
 * NEEDS_MORE_OUTPUT: provide output space and retain unconsumed input. Call
 * again even with empty input to drain any internally buffered output. An
 * output buffer with no remaining space returns this status without progress.
 * DONE: one stream/frame/member is complete and all its output was delivered;
 * trailing input remains unconsumed. Create another decoder to process the
 * next concatenated gzip member or zstd frame (including skippable frames).
 * ERROR: inspect curl_decompress_error(), then free the decoder. Output may
 * include partial data and must not be treated as a successfully decoded body.
 * DONE and ERROR are terminal; subsequent calls return the same status.
 *
 * At HTTP EOF, drain NEEDS_MORE_OUTPUT before checking for DONE. A final
 * NEEDS_MORE_INPUT means truncated data, including an empty encoded body.
 * HTTP content-encoding chains, raw-deflate fallback for mislabeled servers,
 * and concatenation policy belong to the caller. Dictionaries are unsupported.
 */
CURL_DECOMPRESS_EXPORT int curl_decompress_stream(
    CURL_DECOMPRESS *decoder, CURL_DECOMPRESS_OUT_BUFFER *output,
    CURL_DECOMPRESS_IN_BUFFER *input);
/* A borrowed diagnostic string valid until free; NULL if no error occurred.
 * Error text comes from the backend and is not a stable machine-readable API.
 */
CURL_DECOMPRESS_EXPORT const char *curl_decompress_error(
    const CURL_DECOMPRESS *decoder);

#ifdef __cplusplus
}
#endif

#endif
