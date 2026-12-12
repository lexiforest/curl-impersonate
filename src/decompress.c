#define CURL_DECOMPRESS_IMPLEMENTATION
#include <curl-impersonate/decompress.h>

#include <limits.h>
#include <stdlib.h>

#include <brotli/decode.h>
#include <zlib.h>
#include <zstd.h>

struct curl_decompress {
  int encoding;
  int done;
  const char *error;
  union {
    z_stream zlib;
    BrotliDecoderState *brotli;
    ZSTD_DStream *zstd;
  } state;
};

CURL_DECOMPRESS *curl_decompress_create(int encoding)
{
  CURL_DECOMPRESS *decoder;
  int window_bits;
  if(encoding < CURL_DECOMPRESS_GZIP || encoding > CURL_DECOMPRESS_ZSTD)
    return NULL;
  decoder = calloc(1, sizeof(*decoder));
  if(!decoder)
    return NULL;
  decoder->encoding = encoding;
  switch(encoding) {
  case CURL_DECOMPRESS_GZIP:
  case CURL_DECOMPRESS_DEFLATE:
  case CURL_DECOMPRESS_RAW_DEFLATE:
    window_bits = encoding == CURL_DECOMPRESS_GZIP ? MAX_WBITS + 16 :
      encoding == CURL_DECOMPRESS_RAW_DEFLATE ? -MAX_WBITS : MAX_WBITS;
    if(inflateInit2(&decoder->state.zlib, window_bits) != Z_OK) {
      free(decoder);
      return NULL;
    }
    break;
  case CURL_DECOMPRESS_BROTLI:
    decoder->state.brotli = BrotliDecoderCreateInstance(NULL, NULL, NULL);
    if(!decoder->state.brotli) {
      free(decoder);
      return NULL;
    }
    break;
  case CURL_DECOMPRESS_ZSTD:
    decoder->state.zstd = ZSTD_createDStream();
    if(!decoder->state.zstd ||
       ZSTD_isError(ZSTD_initDStream(decoder->state.zstd))) {
      ZSTD_freeDStream(decoder->state.zstd);
      free(decoder);
      return NULL;
    }
    break;
  }
  return decoder;
}

void curl_decompress_free(CURL_DECOMPRESS *decoder)
{
  if(!decoder)
    return;
  switch(decoder->encoding) {
  case CURL_DECOMPRESS_GZIP:
  case CURL_DECOMPRESS_DEFLATE:
  case CURL_DECOMPRESS_RAW_DEFLATE:
    inflateEnd(&decoder->state.zlib);
    break;
  case CURL_DECOMPRESS_BROTLI:
    BrotliDecoderDestroyInstance(decoder->state.brotli);
    break;
  case CURL_DECOMPRESS_ZSTD:
    ZSTD_freeDStream(decoder->state.zstd);
    break;
  }
  free(decoder);
}

static void decompress_zlib(CURL_DECOMPRESS *decoder,
                            CURL_DECOMPRESS_OUT_BUFFER *output,
                            CURL_DECOMPRESS_IN_BUFFER *input)
{
  z_stream *stream = &decoder->state.zlib;
  /* zlib uses uInt lengths even on platforms where size_t is wider. Feed
   * bounded slices without truncating the caller's buffer lengths.
   */
  for(;;) {
    size_t in_size = input->size - input->pos;
    size_t out_size = output->size - output->pos;
    uInt in_count = in_size > UINT_MAX ? UINT_MAX : (uInt)in_size;
    uInt out_count = out_size > UINT_MAX ? UINT_MAX : (uInt)out_size;
    int result;
    stream->next_in = input->src ? (Bytef *)input->src + input->pos : NULL;
    stream->avail_in = in_count;
    stream->next_out = (Bytef *)output->dst + output->pos;
    stream->avail_out = out_count;
    result = inflate(stream, Z_NO_FLUSH);
    input->pos += in_count - stream->avail_in;
    output->pos += out_count - stream->avail_out;
    if(result == Z_STREAM_END) {
      decoder->done = 1;
      return;
    }
    if(result != Z_OK && result != Z_BUF_ERROR) {
      decoder->error = stream->msg ? stream->msg : zError(result);
      return;
    }
    if(output->pos == output->size)
      return;
    /* Drain pending output even without new input when a uInt-sized slice
     * filled up. Otherwise all input has been consumed and output is drained.
     */
    if(input->pos == input->size && stream->avail_out != 0)
      return;
    if(in_count == stream->avail_in && out_count == stream->avail_out) {
      decoder->error = "zlib decoder made no progress";
      return;
    }
  }
}

int curl_decompress_stream(CURL_DECOMPRESS *decoder,
                           CURL_DECOMPRESS_OUT_BUFFER *output,
                           CURL_DECOMPRESS_IN_BUFFER *input)
{
  if(!decoder || decoder->error)
    return CURL_DECOMPRESS_ERROR;
  if(decoder->done)
    return CURL_DECOMPRESS_DONE;
  if(!input || !output || input->pos > input->size ||
     output->pos > output->size || (!input->src && input->size) ||
     (!output->dst && output->size)) {
    decoder->error = "invalid input or output buffer";
    return CURL_DECOMPRESS_ERROR;
  }
  if(output->pos == output->size)
    return CURL_DECOMPRESS_NEEDS_MORE_OUTPUT;

  switch(decoder->encoding) {
  case CURL_DECOMPRESS_GZIP:
  case CURL_DECOMPRESS_DEFLATE:
  case CURL_DECOMPRESS_RAW_DEFLATE:
    decompress_zlib(decoder, output, input);
    break;
  case CURL_DECOMPRESS_BROTLI: {
    size_t available_in = input->size - input->pos;
    size_t available_out = output->size - output->pos;
    const uint8_t *next_in = input->src ?
      (const uint8_t *)input->src + input->pos : NULL;
    uint8_t *next_out = (uint8_t *)output->dst + output->pos;
    BrotliDecoderResult result = BrotliDecoderDecompressStream(
        decoder->state.brotli, &available_in, &next_in,
        &available_out, &next_out, NULL);
    input->pos = input->size - available_in;
    output->pos = output->size - available_out;
    if(result == BROTLI_DECODER_RESULT_ERROR)
      decoder->error = BrotliDecoderErrorString(
          BrotliDecoderGetErrorCode(decoder->state.brotli));
    else if(result == BROTLI_DECODER_RESULT_SUCCESS)
      decoder->done = 1;
    break;
  }
  case CURL_DECOMPRESS_ZSTD: {
    ZSTD_inBuffer in = {input->src, input->size, input->pos};
    ZSTD_outBuffer out = {output->dst, output->size, output->pos};
    size_t result = ZSTD_decompressStream(decoder->state.zstd, &out, &in);
    input->pos = in.pos;
    output->pos = out.pos;
    if(ZSTD_isError(result))
      decoder->error = ZSTD_getErrorName(result);
    else if(result == 0)
      decoder->done = 1;
    break;
  }
  }
  if(decoder->error)
    return CURL_DECOMPRESS_ERROR;
  if(decoder->done)
    return CURL_DECOMPRESS_DONE;
  return output->pos == output->size ? CURL_DECOMPRESS_NEEDS_MORE_OUTPUT :
    CURL_DECOMPRESS_NEEDS_MORE_INPUT;
}

const char *curl_decompress_error(const CURL_DECOMPRESS *decoder)
{
  return decoder ? decoder->error : "invalid decoder";
}
