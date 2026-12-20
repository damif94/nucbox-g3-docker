---
name: cargar-auriculares
description: Load music from metatube onto Damian's underwater MP3 headphones (USB label "S18", 29 GB FAT32). Use when the user wants to load, copy, add or delete music on the headphones/auriculares/auris/S18, or says "cargar música". Handles everything end to end: asks them to plug it in, asks which music, downloads the official album from YouTube if it is not in metatube yet, mounts, converts to MP3, copies, and unmounts.
---

# Load music onto the S18 headphones

The user's underwater headphones show up over USB as a mass-storage device:
FAT32 partition, label **`S18`**, ~29 GB, model "Masstorage" (`8087:1024`).
They run at USB 1.1 speed (12 Mbps, ~1 MB/s): normal for this device, not a fault.
Always find it by **label**, never by `/dev/sdX`: the letter changes between plug-ins
(the Toshiba USB disk takes `sda` or `sdb` too, and must never be touched).

Speak Spanish to the user (rioplatense, like they do). Do the whole thing yourself;
only stop for the two questions below.

## 1. Ask them to plug it in

Ask the user to connect the headphones and tell you when done. Then check:

```bash
blkid -L S18
```

It prints the partition (e.g. `/dev/sda1`). If it prints nothing, wait a few
seconds and retry once, then ask them to check the connection (`lsusb` should
show `8087:1024`).

## 2. Ask which music

List what metatube has (skip hidden folders):

```bash
cd /srv/data/media/metatube && find . -mindepth 1 -maxdepth 2 -not -path '*/.*' | sort
```

Mount first (step 3) so you can also show what is already on the headphones and
free space, then ask in **one** question: what to load from metatube, and whether
to delete anything already on the player. Accept loose names ("el de Campodónico",
"Todo...") and match them to real paths; confirm only if ambiguous.

### 2b. If the album is not in metatube: download it

Search the server first (`find /srv/data/media -maxdepth 4 -iname '*<name>*'`).
If it is not there, download the **official album** with yt-dlp inside the
`metatube` container. Use the artist's official releases, never user-made
playlists (they are often incomplete, clean, sped-up or instrumental versions):

```bash
docker exec metatube yt-dlp --flat-playlist --print '%(id)s | %(title)s' \
  'https://www.youtube.com/@<artist-handle>/releases'
```

Album playlists there have ids starting with `OLAK5uy_`. Pick the one matching
the album (the plain edition unless the user asked for a deluxe/"+" one). If the
handle is unknown, or the channel has no releases tab, or the album is not listed,
ask the user before using any other source.

Download straight to MP3 192k, numbered in album order, into its own folder:

```bash
docker exec metatube yt-dlp -q --no-warnings -x --audio-format mp3 --audio-quality 192K \
  -o '/downloads/<Album>/%(playlist_index)02d - %(title)s.%(ext)s' \
  'https://www.youtube.com/playlist?list=<OLAK5uy_id>'
ls -la "/srv/data/media/metatube/<Album>"
```

Check the track count matches the album. Then load the folder with step 5 as
usual (the files are already MP3, so the script only cleans names and copies).
The download stays in metatube afterwards, so it can be loaded again later.

## 3. Mount

```bash
DEV=$(blkid -L S18)
sudo mkdir -p /mnt/s18
mountpoint -q /mnt/s18 || sudo mount -t vfat -o uid=1000,gid=1000,umask=022,flush,utf8 "$DEV" /mnt/s18
df -h /mnt/s18 | tail -1
find /mnt/s18 -path '/mnt/s18/System Volume Information' -prune -o -type f -print | sort
```

Never add it to fstab: it is plugged in only occasionally. Leave
`System Volume Information` alone.

## 4. Delete (only what the user asked)

`rm` the specific files/folders under `/mnt/s18` the user named. Nothing else.

## 5. Convert and copy

```bash
bash /home/damian/nucbox-g3-docker/.claude/skills/cargar-auriculares/scripts/load.sh "<item>" ["<item>"...]
```

Items are paths relative to `/srv/data/media/metatube` (a folder or a single file).
The script:
- converts anything that is not MP3 (metatube mostly saves `.webm` video) to
  MP3 192k using **ffmpeg inside the `metatube` container** (the host has no ffmpeg),
  in a temp dir `.s18-tmp` it deletes afterwards. Originals are never modified.
- replaces characters the player can't show (`｜ ⧸ ： |` etc.) with ` - `, and
  drops `* ? " < > \` and their fullwidth forms (`＊ ？ ＂ ＜ ＞ ＼`, which yt-dlp
  writes in place of the forbidden ASCII ones).
- a folder goes to `/mnt/s18/<folder>/`, a single file to the player root.
- checks free space before copying, runs `sync`, then lists the player contents.

Run it with a long timeout (conversion of big video files takes minutes; copying
runs at ~1 MB/s). If it fails, the temp dir may remain: remove it with
`docker exec metatube rm -rf /downloads/.s18-tmp`.

## 6. Unmount (always, even after an error)

```bash
sync && sudo umount /mnt/s18 && sudo rmdir /mnt/s18
```

Then tell the user what was loaded/deleted, the free space left, and that they
can unplug it. The player sorts files alphabetically and ignores tags. Albums
downloaded in step 2b are already numbered (`01 - …`), so they play in order. For
anything else without numbers, mention this and offer to number the files if the
user gives the order.
