#!/bin/sh
# Link cemu into ~/.local/bin. No sudo; nothing outside that folder changes.
set -eu

usage() {
  cat <<'EOF'
Usage: ./install.sh [--name NAME] [--uninstall]

Links the cemu command of this checkout into ~/.local/bin.

  --name NAME   link under another name, for when `cemu` is taken
  --uninstall   remove the link again; machines and images stay
EOF
}

fail() {
  printf 'install.sh: %s\n' "$1" >&2
  [ $# -lt 2 ] || printf '            %s\n' "$2" >&2
  exit 1
}

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd -P)
source=$here/cemu
folder=${CEMU_BIN_DIR:-${HOME:?HOME is not set}/.local/bin}
name='' uninstall=''
while [ $# -gt 0 ]; do
  case $1 in
    --name) [ $# -ge 2 ] || fail '--name needs a name'; name=$2; shift ;;
    --uninstall) uninstall=yes ;;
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

# Ours: a link that leads to a cemu checkout, this one or another.
ours() {
  [ -L "$1" ] && [ -f "$1" ] && head -n 2 "$1" 2>/dev/null |
    grep -q '^"""cemu: Linux desktop machines in a browser tab\."""$'
}

if [ -n "$uninstall" ]; then
  if ours "$link"; then
    rm -- "$link"
    echo "Removed $link. Machines and images are still there; see: $source list"
  elif [ -e "$link" ] || [ -L "$link" ]; then
    fail "$link is not a link to cemu, so it stays"
  else
    echo "There is no $link; nothing to do."
  fi
  exit 0
fi

command -v python3 >/dev/null 2>&1 || fail 'Python 3.10 or newer is needed' 'install the package python3'
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || fail 'Python 3.10 or newer is needed'

if { [ -e "$link" ] || [ -L "$link" ]; } && ! ours "$link"; then
  fail "$link exists and is not this program, so it stays." \
    'It may be Cemu, the Wii U emulator. Use another name: ./install.sh --name cemu-desktop'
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
        'Use another name: ./install.sh --name cemu-desktop   To take this one anyway: --name cemu'
    fi
    echo "Note: $other has the same name; the one that comes first in PATH runs."
  fi
  if [ "$name" = cemu ] && [ -x "${place:-.}/Cemu" ] && [ -f "${place:-.}/Cemu" ]; then
    echo "Note: ${place:-.}/Cemu is the Wii U emulator; this program is cemu, in small letters."
  fi
done
IFS=$old_ifs

mkdir -p -- "$folder"
ln -sfn -- "$source" "$link"
echo "Linked $link to $source"
case :$PATH: in
  *":$folder:"*) ;;
  *) echo "Add $folder to your PATH, then log in again." ;;
esac
echo "Next: $name doctor, then $name create"
