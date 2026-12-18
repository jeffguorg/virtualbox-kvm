#!/usr/bin/env bash
# Build the Debian trixie package of VirtualBox with the KVM backend and
# host-bridge networking (the debian/ directory next to this script).
#
# Usage:
#   build.sh [-C|--clean] [-j N|--jobs N] [-o DIR|--out-dir DIR] [SOURCE_ARCHIVE]
#
# Run it on Debian trixie (amd64) with the Build-Depends of debian/control
# installed, on the host itself or in a container or chroot of that release:
#
#   apt-get build-dep --yes packaging/debian
#   cd packaging/debian && ./build.sh
#
# Root is not required: dpkg-buildpackage runs the packaging steps through
# fakeroot, which is one of the Build-Depends.
#
# The package version, the source archive checksum and the patch series come
# from packaging/arch/PKGBUILD, which owns them, and from the repository-root
# patches/ directory. SOURCE_ARCHIVE defaults to VirtualBox-$pkgver.tar.bz2
# next to the PKGBUILD, as for makepkg. Nothing is downloaded.
#
# State:
#   work/ next to this script (WORK_DIR) is the persistent build tree. The
#   unpacked, patched source is reused while the archive and the patch series
#   are unchanged, so repeated builds are incremental; --clean starts over.
#   out/ next to this script (-o, OUT_DIR) receives the .deb files: the
#   package and, split off by dh_strip, a -dbgsym package.
#   -j N (JOBS) is the number of parallel kmk jobs; by default kmk uses one
#   per CPU. SOURCE_DATE_EPOCH fixes the changelog date and the package
#   timestamps.
set -euo pipefail
export LC_ALL=C

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo_root=$(cd -- "$here/../.." && pwd -P)
arch_dir=$repo_root/packaging/arch
pkgbuild=$arch_dir/PKGBUILD
patch_dir=$repo_root/patches
makeself=$arch_dir/makeself.sh

die() {
    printf 'build.sh: %s\n' "$*" >&2
    exit 1
}

usage() {
    # The comment header of this script is its manual.
    awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "${BASH_SOURCE[0]}"
}

log() {
    printf '\n[build] %s\n' "$*"
}

clean=0
jobs=${JOBS:-0}
archive=
out_dir=${OUT_DIR:-}
while (($# > 0)); do
    case $1 in
        -C | --clean) clean=1 ;;
        -j | --jobs | --jobs=*)
            if [[ $1 == --jobs=* ]]; then
                jobs=${1#*=}
            else
                (($# > 1)) || die "$1 needs a value"
                shift
                jobs=$1
            fi
            ;;
        -o | --out-dir | --out-dir=*)
            if [[ $1 == --out-dir=* ]]; then
                out_dir=${1#*=}
            else
                (($# > 1)) || die "$1 needs a value"
                shift
                out_dir=$1
            fi
            ;;
        -h | --help)
            usage
            exit 0
            ;;
        -*) die "unknown option: $1 (see build.sh --help)" ;;
        *)
            [[ -z $archive ]] || die "unexpected argument: $1"
            archive=$1
            ;;
    esac
    shift
done
[[ $jobs =~ ^[0-9]+$ ]] || die "--jobs/JOBS expects a non-negative integer"

# ---------------------------------------------------------------------------
# Preflight.
# ---------------------------------------------------------------------------
for requirement in dpkg-buildpackage dpkg-checkbuilddeps git tar bzip2 sha256sum realpath; do
    command -v "$requirement" >/dev/null 2>&1 ||
        die "$requirement not found: run this on Debian trixie with the build dependencies installed (apt-get build-dep --yes $here)"
done
[[ $(dpkg --print-architecture) == amd64 ]] ||
    die "the package is built for amd64; this system is $(dpkg --print-architecture)"
debian_version=$(cat /etc/debian_version 2>/dev/null || true)
if [[ ${debian_version%%.*} != 13 ]]; then
    printf 'build.sh: note: the packaging targets Debian trixie (13); this system reports "%s"\n' "$debian_version" >&2
fi
(cd "$here" && dpkg-checkbuilddeps) ||
    die "unmet build dependencies; install them with: apt-get build-dep --yes $here"

# ---------------------------------------------------------------------------
# Inputs: the PKGBUILD owns the version, the source archive and its checksum.
# ---------------------------------------------------------------------------
[[ -f $pkgbuild ]] || die "$pkgbuild not found"
eval "$(
    bash -c '
        source "$1" >/dev/null
        printf "pkgver=%q\n" "$pkgver"
        printf "pkgrel=%q\n" "$pkgrel"
        for i in "${!source[@]}"; do
            case ${source[$i]} in
                *VirtualBox-"$pkgver".tar.bz2)
                    printf "archive_name=%q\n" "${source[$i]##*/}"
                    printf "archive_sha256=%q\n" "${sha256sums[$i]}"
                    ;;
            esac
        done
    ' _ "$pkgbuild"
)"
[[ -n ${pkgver:-} && -n ${pkgrel:-} && -n ${archive_name:-} && ${archive_sha256:-} =~ ^[0-9a-f]{64}$ ]] ||
    die "cannot read pkgver, pkgrel and the source archive checksum from $pkgbuild"

archive=$(realpath -e -- "${archive:-$arch_dir/$archive_name}") ||
    die "source archive not found: ${archive:-$arch_dir/$archive_name}"
[[ -f $archive && -r $archive ]] || die "source archive is not a readable file: $archive"

out_dir=$(realpath -m -- "${out_dir:-$here/out}")
work_dir=$(realpath -m -- "${WORK_DIR:-$here/work}")
[[ -n $work_dir && $work_dir != / ]] || die "WORK_DIR must be a directory path"

shopt -s nullglob
patches=("$patch_dir"/*.patch)
shopt -u nullglob
((${#patches[@]} > 0)) || die "no .patch files in $patch_dir"
[[ -f $makeself ]] || die "makeself.sh not found: $makeself"
[[ -f $here/debian/control ]] || die "debian/control not found in $here"

package=$(sed -n 's/^Source: //p' "$here/debian/control")
log "$package $pkgver-$pkgrel from $(basename "$archive") (sha256 $archive_sha256)"
printf 'build tree: %s\nresults:    %s\n' "$work_dir" "$out_dir"

# ---------------------------------------------------------------------------
# 1. Verify the official input, then prepare the source tree.
# ---------------------------------------------------------------------------
printf '%s  %s\n' "$archive_sha256" "$archive" | sha256sum --check --strict -

mkdir -p "$work_dir/src" "$out_dir"
src=$work_dir/src/VirtualBox-$pkgver
stamp=$work_dir/.source.stamp

fingerprint=$(
    {
        printf 'archive %s\n' "$archive_sha256"
        for patch in "${patches[@]}"; do
            printf 'patch %s %s\n' "$(basename "$patch")" "$(sha256sum "$patch" | cut -d' ' -f1)"
        done
    } | sha256sum | cut -d' ' -f1
)

# git apply must not find an enclosing repository: run inside a checkout of
# this repository, it would skip every path outside the current directory and
# still exit 0. Stop its upward search at the build tree and drop any git
# variables inherited from the caller.
git_apply() {
    env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY \
        GIT_CEILING_DIRECTORIES="$work_dir" \
        git -C "$src" apply --whitespace=nowarn "$@"
}

if [[ $clean == 1 || ! -d $src || ! -f $stamp || $(<"$stamp") != "$fingerprint" ]]; then
    log "unpacking the archive and applying ${#patches[@]} patches"
    rm -rf "$work_dir/src"
    mkdir -p "$work_dir/src"
    tar -xjf "$archive" -C "$work_dir/src"
    for patch in "${patches[@]}"; do
        log "applying $(basename "$patch")"
        # git apply matches the recorded context exactly: no fuzz, unlike a
        # plain "patch -Np1".
        git_apply "$patch"
        # Confirm that the tree now carries the patch by checking that it can
        # be undone.
        git_apply --check --reverse "$patch"
    done
    printf '%s\n' "$fingerprint" >"$stamp"
else
    log "reusing the prepared source tree $src"
fi

# ---------------------------------------------------------------------------
# 2. Overlay the packaging. The upstream debian/ directory packages a
#    different, split layout and is replaced wholesale.
# ---------------------------------------------------------------------------
log "installing the packaging files"
rm -rf "$src/debian"
cp -a "$here/debian" "$src/debian"

maintainer=$(sed -n 's/^Maintainer: //p' "$src/debian/control")
if ((${SOURCE_DATE_EPOCH:-0} > 0)); then
    changelog_date=$(date --utc --rfc-email --date="@${SOURCE_DATE_EPOCH}")
else
    changelog_date=$(date --rfc-email)
fi
sed -e "s|@PACKAGE@|$package|g" \
    -e "s|@VERSION@|$pkgver-$pkgrel|g" \
    -e "s|@VBOX_VERSION@|$pkgver|g" \
    -e "s|@MAINTAINER@|$maintainer|g" \
    -e "s|@DATE@|$changelog_date|g" \
    "$src/debian/changelog.in" >"$src/debian/changelog"
rm "$src/debian/changelog.in"

# configure requires a 'makeself' tool, which is only used for the .run
# installer that is never produced here (same workaround as the PKGBUILD).
mkdir -p "$work_dir/tools-bin"
install -m755 "$makeself" "$work_dir/tools-bin/makeself"
export PATH="$work_dir/tools-bin:$PATH"

# ---------------------------------------------------------------------------
# 3. Build and package.
# ---------------------------------------------------------------------------
if ((jobs > 0)); then
    export DEB_BUILD_OPTIONS=${DEB_BUILD_OPTIONS:+$DEB_BUILD_OPTIONS }parallel=$jobs
fi

cd "$src"
rm -f "$work_dir"/src/*.deb
dpkg-buildpackage --build=binary --no-sign 2>&1 | tee "$work_dir/build.log"

# ---------------------------------------------------------------------------
# 4. Collect the results.
# ---------------------------------------------------------------------------
shopt -s nullglob
debs=("$work_dir"/src/*.deb)
shopt -u nullglob
((${#debs[@]} > 0)) || die "dpkg-buildpackage produced no .deb file"
cp -f "${debs[@]}" "$out_dir/"

log "results in $out_dir"
(cd "$out_dir" && ls -l -- *.deb && sha256sum -- *.deb)
