#!/bin/sh
# Installs the cemu command for your user. No sudo; everything goes into ~/.local.
#
#   curl -fsSL https://raw.githubusercontent.com/alimohammed1624/cemu/main/install.sh | sh
#
# From a pipe it downloads cemu into ~/.local/lib/cemu. In a checkout,
# ./install.sh links that checkout. Run it again to update.
set -eu

repository=https://github.com/alimohammed1624/cemu
address=https://raw.githubusercontent.com/alimohammed1624/cemu/main/install.sh

usage() {
  cat <<END
Usage: $again [--name NAME] [--uninstall]

Links the cemu command into ~/.local/bin.

  --name NAME   link under another name, for when \`cemu\` is taken
  --uninstall   remove the command again; machines and images stay
END
}

fail() {
  printf 'install.sh: %s\n' "$1" >&2
  [ $# -lt 2 ] || printf '            %s\n' "$2" >&2
  exit 1
}

# Ours: a link that leads to a cemu checkout, this one or another.
ours() {
  [ -L "$1" ] && [ -f "$1" ] && head -n 2 "$1" 2>/dev/null |
    grep -q '^"""cemu: Linux desktop machines in a browser tab\."""$'
}

# Puts a fresh copy into $program. The old one stays until the new one is complete.
download() {
  if [ -e "$program" ] && [ ! -f "$program/$marker" ]; then
    fail "$program exists and is not from this installer, so it stays"
  fi
  for tool in tar gzip; do
    command -v "$tool" >/dev/null 2>&1 || fail "$tool is needed to unpack the download"
  done
  archive=${CEMU_ARCHIVE:-$repository/archive/${CEMU_REF:-main}.tar.gz}
  mkdir -p -- "$(dirname -- "$program")"
  work=$(mktemp -d "$program.XXXXXX")
  trap 'rm -rf -- "$work"' EXIT
  trap 'exit 1' HUP INT TERM
  echo "Downloading $archive"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 -o "$work/archive" "$archive" || fail 'the download failed'
  elif command -v wget >/dev/null 2>&1; then
    wget -qO "$work/archive" "$archive" || fail 'the download failed'
  else
    fail 'curl or wget is needed for the download'
  fi
  mkdir "$work/new"
  tar -xzf "$work/archive" -C "$work/new" --strip-components=1 || fail 'the download is damaged'
  [ -f "$work/new/cemu" ] || fail 'the download does not contain cemu'
  : >"$work/new/$marker"
  [ ! -e "$program" ] || mv -- "$program" "$work/old"
  mv -- "$work/new" "$program"
}

uninstall() {
  found=''
  if [ -f "$program/$marker" ] && { [ -n "$piped" ] || [ "$here" = "$program" ]; }; then
    for each in "$folder"/*; do
      if [ -L "$each" ] && [ "$(readlink -- "$each")" = "$program/cemu" ]; then
        rm -- "$each"
        echo "Removed $each"
      fi
    done
    rm -rf -- "$program"
    echo "Removed $program. Machines and images are still there."
    echo "To get the command back: curl -fsSL $address | sh"
    found=yes
  fi
  if ours "$link"; then
    kept=$(readlink -f -- "$link")
    rm -- "$link"
    echo "Removed $link. Machines and images are still there; see: $kept list"
  elif [ -e "$link" ] || [ -L "$link" ]; then
    fail "$link is not a link to cemu, so it stays"
  elif [ -z "$found" ]; then
    echo "There is no $link; nothing to do."
  fi
}

# In a function, so that a download that breaks off runs nothing.
main() {
  : "${HOME:?HOME is not set}"
  program=$HOME/.local/lib/cemu
  marker=.from-install-sh
  folder=${CEMU_BIN_DIR:-$HOME/.local/bin}
  here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
  if [ "${0##*/}" = install.sh ] && [ -f "$here/cemu" ]; then
    piped='' again=./install.sh source=$here/cemu
  else
    piped=yes again="curl -fsSL $address | sh -s --" source=$program/cemu
  fi

  name='' remove=''
  while [ $# -gt 0 ]; do
    case $1 in
      --name) [ $# -ge 2 ] || fail '--name needs a name'; name=$2; shift ;;
      --uninstall) remove=yes ;;
      -h|--help) usage; exit 0 ;;
      *) usage >&2; exit 2 ;;
    esac
    shift
  done
  chosen=$name
  name=${name:-cemu}
  case $name in
    *[!A-Za-z0-9._-]*|.*|-*) fail "'$name' is not a usable command name" ;;
  esac
  link=$folder/$name

  if [ -n "$remove" ]; then
    uninstall
    exit 0
  fi

  [ "$(uname -s)" = Linux ] || fail 'cemu needs Linux'
  command -v python3 >/dev/null 2>&1 || fail 'Python 3.10 or newer is needed' 'install the package python3'
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || fail 'Python 3.10 or newer is needed'

  if { [ -e "$link" ] || [ -L "$link" ]; } && ! ours "$link"; then
    fail "$link exists and is not this program, so it stays." \
      "It may be Cemu, the Wii U emulator. Use another name: $again --name cemu-desktop"
  fi

  # The Wii U emulator Cemu may be installed under the same name elsewhere.
  old_ifs=$IFS; IFS=:
  for place in $PATH; do
    IFS=$old_ifs
    other=${place:-.}/$name
    if [ "$other" != "$link" ] && [ -f "$other" ] && [ -x "$other" ] && ! ours "$other" &&
       [ "$(readlink -f -- "$other")" != "$source" ]; then
      if [ -z "$chosen" ]; then
        fail "there is another program called $name: $other (Cemu, the Wii U emulator?)" \
          "Use another name: $again --name cemu-desktop   To take this one anyway: --name cemu"
      fi
      echo "Note: $other has the same name; the one that comes first in PATH runs."
    fi
    if [ "$name" = cemu ] && [ -x "${place:-.}/Cemu" ] && [ -f "${place:-.}/Cemu" ]; then
      echo "Note: ${place:-.}/Cemu is the Wii U emulator; this program is cemu, in small letters."
    fi
  done
  IFS=$old_ifs

  [ -z "$piped" ] || download
  mkdir -p -- "$folder"
  ln -sfn -- "$source" "$link"
  echo "Linked $link to $source"
  case :$PATH: in
    *":$folder:"*) ;;
    *) echo "Add $folder to your PATH, then log in again." ;;
  esac
  echo "Next: $name doctor, then $name create"
}

main "$@"
