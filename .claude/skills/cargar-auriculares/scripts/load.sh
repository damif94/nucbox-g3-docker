#!/usr/bin/env bash
# Converts metatube items to MP3 and copies them to the mounted S18 player.
#
# Usage: load.sh <item> [<item>...]
#   <item> = a folder or file path relative to /srv/data/media/metatube
#   - folder  -> /mnt/s18/<folder name>/  (only its direct files)
#   - file    -> /mnt/s18/ (root)
#
# Expects the player to be mounted at /mnt/s18 already. Does not unmount.
# ffmpeg is not on the host: conversion runs inside the `metatube` container,
# which sees /srv/data/media/metatube as /downloads.
set -euo pipefail

SRC=/srv/data/media/metatube
MNT=/mnt/s18
TMP_HOST="$SRC/.s18-tmp"
TMP_CT=/downloads/.s18-tmp

[ $# -ge 1 ] || { echo "Usage: load.sh <item>..." >&2; exit 2; }
mountpoint -q "$MNT" || { echo "ERROR: $MNT is not mounted" >&2; exit 1; }
docker exec metatube true || { echo "ERROR: metatube container is not running" >&2; exit 1; }
for item in "$@"; do
  [ -e "$SRC/$item" ] || { echo "ERROR: not found: $SRC/$item" >&2; exit 1; }
done

docker exec metatube rm -rf "$TMP_CT"

# Convert (or copy, if already MP3) into the temp dir, one subfolder per item.
for item in "$@"; do
  docker exec metatube sh -c '
    set -e
    tmp="$1"; item="/downloads/$2"
    clean() {
      printf "%s" "$1" \
        | sed "s/ *[｜⧸／|：:][｜⧸／|：: ]*/ - /g; s/[*?\"<>\\\\＊？＂＜＞＼]//g; s/  */ /g; s/^ *//; s/ *$//"
    }
    if [ -d "$item" ]; then
      out="$tmp/$(clean "$(basename "$item")")"; list=$(find "$item" -maxdepth 1 -type f | sort)
    else
      out="$tmp/_root"; list="$item"
    fi
    mkdir -p "$out"
    echo "$list" | while IFS= read -r f; do
      [ -n "$f" ] || continue
      base=$(basename "$f"); ext=$(echo "${base##*.}" | tr "A-Z" "a-z"); name=$(clean "${base%.*}")
      case "$ext" in
        mp3) cp "$f" "$out/$name.mp3"; echo "COPY $name" ;;
        webm|m4a|opus|ogg|mp4|mkv|flac|wav|aac|mov)
          ffmpeg -nostdin -loglevel error -y -i "$f" -vn -c:a libmp3lame -b:a 192k \
            -map_metadata -1 -metadata title="$name" "$out/$name.mp3" && echo "CONV $name" ;;
        *) echo "SKIP $base" ;;
      esac
    done
  ' sh "$TMP_CT" "$item"
done

# Space check before touching the player.
need=$(du -sk "$TMP_HOST" | cut -f1)
avail=$(df -k --output=avail "$MNT" | tail -1 | tr -d ' ')
if [ "$need" -ge "$avail" ]; then
  echo "ERROR: needs ${need} KB, player has ${avail} KB free. Nothing copied." >&2
  docker exec metatube rm -rf "$TMP_CT"; exit 1
fi

# Copy to the player.
for d in "$TMP_HOST"/*/; do
  name=$(basename "$d")
  if [ "$name" = "_root" ]; then dest="$MNT"; else dest="$MNT/$name"; mkdir -p "$dest"; fi
  cp "$d"*.mp3 "$dest/" 2>/dev/null || true
done
sync

docker exec metatube rm -rf "$TMP_CT"
echo "--- player contents:"
find "$MNT" -path "$MNT/System Volume Information" -prune -o -type f -print | sed "s|^$MNT/||" | sort
df -h "$MNT" | tail -1
