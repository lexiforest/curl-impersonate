API Reference
=============

The following ``CURLOPT_*`` options, ``CURLINFO_*`` values, and CLI arguments are
added by curl-impersonate and are not part of upstream curl.

Many of them are applied automatically by ``curl_easy_impersonate()`` given a preset
fingerprint. 

If you want to customize the fingerprint, or create your own impersonation target, below
is all the options we have added on top of vanilla curl:

Impersonation and Headers
-------------------------

``CURLOPT_IMPERSONATE`` (string)
  The master option for setting an impersonation target. The format is
  ``name[:yes|no]``. The optional suffix controls whether default browser headers are
  enabled.
  Command line: ``--impersonate <target>``.

``CURLOPT_HTTPBASEHEADER`` (slist)
  A list of headers used by the impersonated browser. If given, it is merged with
  ``CURLOPT_HTTPHEADER``. When ``curl_easy_impersonate()`` is called with
  ``default_headers`` enabled, this is where the built-in browser header set is applied.
  Command line: no direct equivalent.

Profiles may also provide separate HTTP/3 default headers. These are selected
after HTTP/3 is negotiated and merged with ``CURLOPT_HTTPHEADER`` using the
same application-override rules. HTTP/2 and HTTP/1.1 use the regular defaults.

``CURLOPT_HTTPHEADER_ORDER`` (string)
  Comma-separated order for normal HTTP headers. e.g. ``Host,User-Agent,Cookie``. This
  is particularly useful for impersonating the http/1.1 behavior.
  Command line: ``--http-header-order <headers>``.

``CURLOPT_FORM_BOUNDARY`` (string)
  Sets the multipart ``form-data`` boundary style. Possible values: ``webkit``, for
  webkit and blink based browsers, e.g. Safari and Chrome. ``firefox``, for Gecko based
  browsers, e.g. Firefox.
  Command line: ``--form-boundary <style>``.

TLS
---

``CURLOPT_SSL_SIG_HASH_ALGS`` (string)
  Sets the TLS signature hash algorithms. Note that upstream curl later
  implemented a similar option as option 328, but curl-impersonate keeps this name for
  compatibility. See RFC 5246 section 7.4.1.4.1.
  Command line: ``--signature-hashes <algorithm list>``.

``CURLOPT_SSL_ENABLE_ALPS`` (long)
  Enables or disables ALPS in TLS. Note that recent versions of Chrome started using a
  new ID for ALPS.
  Command line: ``--alps``.

``CURLOPT_SSL_CERT_COMPRESSION`` (string)
  Comma-separated list of certificate compression algorithms to advertise in the TLS
  ClientHello. Supported values are ``zlib`` and ``brotli`` and ``zstd``. See RFC 8879.
  Command line: ``--cert-compression <algorithm list>``.

``CURLOPT_SSL_ENABLE_TICKET`` (long)
  Enables or disables the TLS session ticket extension defined by RFC 5077.
  Command line: ``--tls-session-ticket`` / ``--no-tls-session-ticket``.

``CURLOPT_SSL_PERMUTE_EXTENSIONS`` (long)
  Enables or disables BoringSSL's permuted-extension behavior. This is the default
  behavior of Chrome 110 and later.
  Command line: ``--tls-permute-extensions``.

``CURLOPT_TLS_GREASE`` (long)
  Enables TLS GREASE behavior.
  Command line: ``--tls-grease``.

``CURLOPT_TLS_EXTENSION_ORDER`` (string)
  Sets an explicit TLS extension order, in a format such as ``0-5-10``.
  Command line: ``--tls-extension-order <order>``.

``CURLOPT_TLS_KEY_USAGE_NO_CHECK`` (long)
  Disable the TLS key usage check.
  Command line: no direct equivalent.

``CURLOPT_TLS_SIGNED_CERT_TIMESTAMPS`` (long)
  Enables TLS signed certificate timestamps.
  Command line: ``--tls-signed-cert-timestamps``.

``CURLOPT_TLS_STATUS_REQUEST`` (long)
  Enables the TLS status request extension.
  Command line: no direct equivalent.

``CURLOPT_TLS_DELEGATED_CREDENTIALS`` (string)
  Controls Firefox-style delegated credentials. e.g. ``ecdsa_secp256r1_sha256:ecdsa_secp384r1_sha384:ecdsa_secp521r1_sha512:ecdsa_sha1``
  Command line: ``--tls-delegated-credentials <value>``.

``CURLOPT_TLS_TRUST_ANCHORS`` (string)
  Advertises requested trust anchor identifiers in the TLS ClientHello. The value is a
  comma-separated list of relative OIDs in dotted-decimal notation, relative to the
  ``1.3.6.1.4.1`` private-enterprise prefix. For example, ``32473.1,32473.2``. Spaces
  and tabs around each identifier are ignored, and the identifiers are sent in random
  order. An empty string advertises support without requesting a specific trust anchor.
  This option does not change certificate verification or the local CA trust store.
  Command line: ``--tls-trust-anchors <OID list>``.

``CURLOPT_TLS_RECORD_SIZE_LIMIT`` (long)
  Controls Firefox-style TLS record size limit behavior. The typical value is ``16385``
  Command line: ``--tls-record-size-limit <integer>``.

``CURLOPT_TLS_KEY_SHARES_LIMIT`` (long)
  Controls Firefox-style ``key_shares_limit`` behavior. The typical value is ``3``
  Command line: ``--tls-key-shares-limit <integer>``.

``CURLOPT_TLS_USE_NEW_ALPS_CODEPOINT`` (long)
  Uses the new ALPS codepoint.
  Command line: ``--tls-use-new-alps-codepoint``.

HTTP/2
------

``CURLOPT_HPACK_POLICY`` (string)
  Selects the request encoder with ``--hpack-policy <policy>``. Accepted values
  are ``chrome``, ``firefox``, ``safari``, and ``default``. Passing ``NULL`` or
  ``default`` restores nghttp2's normal behavior. Safari currently uses
  nghttp2's native encoding rules. Chrome and Firefox allow the peer to
  increase the request table beyond 4096 bytes. Firefox always Huffman
  encodes literals and sends paths as literals.

  **Privacy consideration** — Chrome permits incremental indexing of
  Authorization and short Cookie values. This can retain credentials in
  the connection's compression table. Firefox and Safari mark these fields
  as never indexed.

``CURLOPT_HTTP2_DATA_FRAME_SIZE`` (long)
  Limits the DATA payload to 1–16384 bytes. Flow control and short writes
  can reduce it further. Use ``--http2-data-frame-size <bytes>`` on the CLI.

``CURLOPT_HTTP2_HEADERS_FRAME_SIZE`` (long)
  Limits each HEADERS and CONTINUATION payload to 6–16384 bytes, including
  any five-byte priority field. Use ``--http2-headers-frame-size <bytes>``
  on the CLI.

Both limits exclude the nine-byte frame header. Zero restores the default
of 16384 bytes. These controls are independent of the HPACK policy and
of the HTTP/2 SETTINGS advertised to the peer. Set them after selecting
a profile with libcurl. Explicit CLI options override preset values.

=================  ========  =====  =======
Profile family     HPACK     DATA   HEADERS
=================  ========  =====  =======
Chrome and Edge    chrome    16375  16374
Firefox and Tor    firefox   16000  16384
Safari             safari    16374  16384
=================  ========  =====  =======

``CURLOPT_HTTP2_PSEUDO_HEADERS_ORDER`` (string)
  Sets the order of the HTTP/2 pseudo-headers. The value must contain the letters
  ``m``, ``a``, ``s``, and ``p``, representing ``:method``, ``:authority``,
  ``:scheme``, and ``:path`` in the desired order of appearance in the HTTP/2 HEADERS
  frame. For example: ``masp``.
  Command line: ``--http2-pseudo-headers-order <order>``.

``CURLOPT_HTTP2_SETTINGS`` (string)
  Sets HTTP/2 settings frame keys and values, in the format ``1:v;2:v;3:v``. For
  example: ``1:65536;3:1000;4:6291456;6:262144``.
  Command line: ``--http2-settings <settings>``.

``CURLOPT_HTTP2_WINDOW_UPDATE`` (long)
  Sets the initial connection-level WINDOW_UPDATE increment on stream 0.
  For example, ``15663105`` increases the connection window by that many bytes.
  Command line: ``--http2-window-update <integer>``.

``CURLOPT_HTTP2_STREAMS`` (string)
  Use ``first_id:target_window`` to set the first request stream ID and
  per-stream receive window in bytes on a new HTTP/2 connection. The ID must
  be positive and odd. For example, ``3:12582912`` starts on stream 3 and
  raises each request's window to 12 MiB with a WINDOW_UPDATE after HEADERS.
  The increment is the target minus SETTINGS_INITIAL_WINDOW_SIZE. A zero or
  negative difference sends no update. Use ``15:0`` to set only the first
  stream ID or ``0`` to disable both overrides.

  The old four-field format for standalone PRIORITY frames is no longer
  accepted. The priority flag, weight and exclusive bit in HEADERS remain
  independent of this option. Once the server advertises
  ``SETTINGS_NO_RFC7540_PRIORITIES=1``, nghttp2 omits these fields from
  subsequent HEADERS frames.
  Command line: ``--http2-streams <value>``.

``CURLOPT_HTTP2_NO_PRIORITY`` (long)
  Prevents curl-impersonate from setting the priority bit in the HTTP/2 HEADERS frame.
  Command line: ``--http2-no-priority``.

``CURLOPT_STREAM_WEIGHT`` (long)
  Sets the HTTP/2 priority weight in HEADERS, from 1 to 256.
  Command line: ``--http2-stream-weight <weight>``.

``CURLOPT_STREAM_EXCLUSIVE`` (long)
  Sets HTTP/2 stream exclusiveness as ``0`` or ``1``.
  Command line: ``--http2-stream-exclusive <0|1>``.

HTTP/3 and QUIC
---------------

``CURLOPT_HTTP3_PSEUDO_HEADERS_ORDER`` (string)
  Sets the order of the HTTP/3 pseudo-headers. The value must contain the letters
  ``m``, ``a``, ``s``, and ``p``, representing ``:method``, ``:authority``,
  ``:scheme``, and ``:path`` in the desired order of appearance in the HTTP/3 HEADERS
  frame. This is the HTTP/3 analogue of ``CURLOPT_HTTP2_PSEUDO_HEADERS_ORDER``.
  Command line: ``--http3-pseudo-headers-order <order>``.

``CURLOPT_HTTP3_HTTPHEADER`` (slist)
  Sets HTTP/3-specific custom headers. When set, this list is used instead of
  the merged profile defaults and ``CURLOPT_HTTPHEADER`` for HTTP/3 requests.
  To override individual profile headers while retaining the other defaults,
  use ``CURLOPT_HTTPHEADER`` instead.
  Command line: ``--http3-httpheader <header/@file>``. Specify the option once for each
  header, or use ``@file`` to read headers from a file.

``CURLOPT_HTTP3_HTTPHEADER_ORDER`` (string)
  Sets the comma-separated order for normal HTTP headers in HTTP/3 requests. When set,
  it overrides ``CURLOPT_HTTPHEADER_ORDER`` for HTTP/3.
  Command line: ``--http3-httpheader-order <headers>``.

``CURLOPT_HTTP3_SSL_EC_CURVES`` (string)
  Sets the TLS key exchange groups used for HTTP/3 connections. When set, it overrides
  ``CURLOPT_SSL_EC_CURVES`` for QUIC TLS.
  Command line: ``--http3-curves <algorithm list>``.

``CURLOPT_HTTP3_SETTINGS`` (string)
  Sets HTTP/3 settings frame keys and values, in the format ``1:v;6:v;7:v``.
  Command line: ``--http3-settings <settings>``.

``CURLOPT_QUIC_CID_LENGTH`` (string)
  Sets the browser profile used to choose the initial QUIC destination and source
  connection ID lengths. Supported values are ``webkit``, which uses an 8-byte
  destination connection ID and an empty source connection ID, and ``firefox``, which
  uses a randomized destination connection ID length from 8 to 20 bytes and a 3-byte
  source connection ID.
  Command line: ``--quic-cid-length <profile>``.

``CURLOPT_QUIC_INITIAL_PACKET_NUMBER`` (long)
  Sets the initial QUIC packet number for HTTP/3 connections. Accepts values from
  ``0`` to ``2147483647`` (``INT32_MAX``) for a fixed packet number, or ``-1`` to
  use Firefox-style randomization with Neqo's biased distribution from ``1`` to
  ``1024`` for each new QUIC connection. The default is ``0``; an impersonation
  profile may override it. Values outside this range return
  ``CURLE_BAD_FUNCTION_ARGUMENT`` from ``curl_easy_setopt()``.
  Command line: ``--quic-initial-packet-number <num>`` (requires HTTP/3 support).

``CURLOPT_QUIC_TRANSPORT_PARAMETERS`` (string)
  Sets QUIC transport parameters, in the format ``id:value;id:value``.
  Command line: ``--quic-transport-params <params>``.

``CURLOPT_HTTP3_SIG_HASH_ALGS`` (string)
  Sets signature hash algorithms for HTTP/3 QUIC TLS. If set, this is used instead of
  ``CURLOPT_SSL_SIGNATURE_ALGORITHMS`` for QUIC connections.
  Command line: ``--http3-sig-hash-algs <algorithm list>``.

``CURLOPT_HTTP3_TLS_EXTENSION_ORDER`` (string)
  Sets TLS extension order for HTTP/3 QUIC TLS. If set, this is used instead of
  ``CURLOPT_TLS_EXTENSION_ORDER`` for QUIC connections.
  Command line: ``--http3-tls-extension-order <order>``.

WebSockets
----------

``CURLWS_PERMESSAGE_DEFLATE`` (bit in ``CURLOPT_WS_OPTIONS``)
  Enables negotiation of the WebSocket ``permessage-deflate`` extension.
  Set this before the WebSocket handshake. When the server accepts the
  extension, libcurl compresses outgoing text and binary messages and
  decompresses incoming messages; applications continue to use
  ``curl_ws_send()`` and ``curl_ws_recv()`` with uncompressed payloads.
  Control frames remain uncompressed. If the server does not negotiate
  compression, the connection uses uncompressed messages.

  Compression is opt-in and requires zlib. Combining this bit with
  ``CURLWS_RAW_MODE`` returns ``CURLE_BAD_FUNCTION_ARGUMENT``; a build without
  zlib returns ``CURLE_NOT_BUILT_IN``. There is no direct CLI equivalent.

  .. code-block:: c

     curl_easy_setopt(curl, CURLOPT_WS_OPTIONS, CURLWS_PERMESSAGE_DEFLATE);

``CURLOPT_WS_HTTPHEADER`` (slist)
  Sets WebSocket-specific custom headers. When set, this list is used instead of
  ``CURLOPT_HTTPHEADER`` for ``ws://`` and ``wss://`` requests.
  Command line: ``--ws-httpheader <header/@file>``. Specify the option once for each
  header, or use ``@file`` to read headers from a file.

``CURLOPT_WS_HTTPHEADER_ORDER`` (string)
  Sets the comma-separated order for normal HTTP headers in WebSocket requests. When
  set, it overrides ``CURLOPT_HTTPHEADER_ORDER`` for WebSockets.
  Command line: ``--ws-httpheader-order <headers>``.

``CURLOPT_WS_SSL_DISABLE_TICKET`` (long)
  Disables the TLS session ticket extension for secure WebSocket requests when set to a
  non-zero value.
  Command line: ``--ws-disable-session-ticket``.

``CURLOPT_WS_SSL_CERT_COMPRESSION`` (string)
  Sets the certificate compression algorithms advertised for secure WebSocket requests.
  Supported values are ``zlib``, ``brotli``, and ``zstd``. When set, this value
  overrides ``CURLOPT_SSL_CERT_COMPRESSION`` for WebSockets.
  Command line: ``--ws-cert-compression <algorithm list>``.

Proxy and Cookies
-----------------

When origin DNS resolution is delegated to an HTTP proxy or a SOCKS4a/SOCKS5h
proxy, curl-impersonate also skips direct HTTPS DNS-record lookups for that
origin. This keeps those lookups from bypassing the proxy's DNS handling.
Local-resolution SOCKS modes retain local DNS behavior.

``CURLOPT_PROXY_CREDENTIAL_NO_REUSE`` (long)
  Prevents reuse of TLS sessions or connections across different proxy credentials.
  Command line: ``--proxy-credential-no-reuse``.

``CURLOPT_SPLIT_COOKIES`` (long)
  Splits cookies into separate ``Cookie:`` headers. For http/1.1, Cookies are joined as
  a single header. For http/2 and http/3, Cookies are separated for better compression
  rate.
  Command line: ``--split-cookies`` / ``--no-split-cookies``.

Redirects
---------

``CURLFOLLOW_SAFE`` (long)
  A value for ``CURLOPT_FOLLOWLOCATION`` that follows redirects but rejects a redirected
  connection when its resolved address is IPv4 loopback, RFC 1918 private, or link-local,
  or IPv6 loopback, unique-local, or link-local. This SSRF protection applies to
  redirected requests, not to the initial URL.
  Command line: ``--location-safe`` / ``--no-location-safe``.

``CURLOPT_HTTPHEADER_ORDER_REDIRECTED`` (string)
  Sets the order of regular headers on followed redirects when the outgoing
  request includes ``Sec-Fetch-Mode: navigate``. This rule applies to presets,
  custom fingerprints and explicit overrides. The first request and requests
  with a missing or different mode keep their usual order.

  The redirect order takes precedence over ``CURLOPT_HTTPHEADER_ORDER`` and
  ``CURLOPT_HTTP3_HTTPHEADER_ORDER``. A configured WebSocket order takes
  priority. List each name once, separated by commas, even for repeated
  headers such as Cookie. Set this option after applying a profile to override
  its order. Pass ``NULL`` to clear the order on a reused handle.
  Command line: ``--http-header-order-redirected <headers>``.

Transfer Information
--------------------

``CURLINFO_COOKIECHANGES`` (slist)
  Returns the accepted cookie mutations received from servers during the latest
  transfer. Each entry begins with ``SET`` or ``DELETE``, followed by a tab and the
  cookie in Netscape cookie-file format. Pass a ``struct curl_slist **`` to
  ``curl_easy_getinfo()`` and free the returned list with ``curl_slist_free_all()``.
  Command line: no direct equivalent.

``CURLINFO_REDIRECT_HISTORY`` (slist)
  Returns the redirects followed during the latest transfer in request order. Each entry
  contains the response status code, a tab, and the request URL that returned that
  status. The final response is not included. Pass a ``struct curl_slist **`` to
  ``curl_easy_getinfo()`` and free the returned list with ``curl_slist_free_all()``.
  Command line: no direct equivalent.
