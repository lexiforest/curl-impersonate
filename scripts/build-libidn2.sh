#!/bin/sh
set -eu

build_dir=${BUILD_DIR:-build}
root_dir=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
case "$build_dir" in
  /*) ;;
  *) build_dir="$root_dir/$build_dir" ;;
esac
install_dir="$build_dir/deps/install"
src_dir="$build_dir/deps/src"
build_deps_dir="$build_dir/deps/build"
downloads_dir="$build_dir/deps/downloads"

libidn2_version="2.3.8"
libidn2_sha256="f557911bf6171621e1f72ff35f5b1825bb35b52ed45325dcdee931e5d3c0787a"
libidn2_urls="\
https://mirrors.ocf.berkeley.edu/gnu/libidn/libidn2-$libidn2_version.tar.gz \
https://ftp.fau.de/gnu/libidn/libidn2-$libidn2_version.tar.gz \
https://ftp.nluug.nl/pub/gnu/libidn/libidn2-$libidn2_version.tar.gz \
https://ftpmirror.gnu.org/gnu/libidn/libidn2-$libidn2_version.tar.gz \
https://ftp.gnu.org/gnu/libidn/libidn2-$libidn2_version.tar.gz"

make_cmd=${MAKE:-make}
if command -v gmake >/dev/null 2>&1; then
  make_cmd=${MAKE:-gmake}
fi
make_jobs=
if [ -n "${JOBS:-}" ]; then
  make_jobs="-j$JOBS"
fi

host_arg=
if [ -n "${ZIG_FLAGS:-}" ]; then
  set -- $ZIG_FLAGS
  while [ "$#" -gt 0 ]; do
    if [ "$1" = "-target" ] && [ "$#" -gt 1 ]; then
      target=${2%%.[0-9]*}
      host_arg="--host=$target"
      break
    fi
    shift
  done
fi

mkdir -p "$downloads_dir" "$src_dir" "$build_deps_dir" "$install_dir"

included_unistring_marker="$install_dir/.libidn2-included-unistring"
if [ ! -f "$install_dir/lib/libidn2.a" ] || [ ! -f "$included_unistring_marker" ]; then
  archive="$downloads_dir/libidn2-$libidn2_version.tar.gz"
  verified=
  if [ ! -f "$archive" ] || \
      [ "$(cmake -E sha256sum "$archive" | cut -d ' ' -f 1)" != \
        "$libidn2_sha256" ]; then
    for libidn2_url in $libidn2_urls; do
      rm -f "$archive"
      if curl -fL --connect-timeout 15 --max-time 120 \
        "$libidn2_url" -o "$archive" && \
        [ "$(cmake -E sha256sum "$archive" | cut -d ' ' -f 1)" = \
          "$libidn2_sha256" ]; then
        verified=1
        break
      fi
    done
    if [ -z "$verified" ]; then
      echo "Failed to get libidn2 archive"
      rm -f "$archive"
      exit 1
    fi
  fi
  rm -rf "$src_dir/libidn2" "$build_deps_dir/libidn2"
  mkdir -p "$src_dir/libidn2" "$build_deps_dir/libidn2"
  tar -xf "$archive" -C "$src_dir/libidn2" --strip-components=1
  cd "$build_deps_dir/libidn2"
  PKG_CONFIG_PATH="$install_dir/lib/pkgconfig" \
    "$src_dir/libidn2/configure" \
      --prefix="$install_dir" \
      --disable-shared \
      --enable-static \
      --with-pic \
      --disable-nls \
      --with-included-libunistring \
      $host_arg
  "$make_cmd" MAKEFLAGS="$make_jobs"
  "$make_cmd" install MAKEFLAGS=
  touch "$included_unistring_marker"
fi
