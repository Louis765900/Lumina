# Lumina v2.0.0 Manual Testing

Use this checklist before distributing a build.

## 1. Launch

- Start `dist/Lumina.exe` as Administrator.
- Confirm no Python traceback or console appears.
- Confirm first-launch wizard appears when settings are absent.
- Complete the wizard and confirm Home opens.
- Confirm the guided tour with Lumi starts by itself after the wizard and its six steps highlight the right elements.
- Close Lumina in the middle of the tour, reopen it, and confirm the tour resumes at the same step.
- Finish the tour, reopen Lumina, and confirm it does not start again; confirm "Visite guidée" in the sidebar and F1 replay it.
- Repeat the tour with Windows display scaling at 125 % and 150 % and with a small window: the bubble must stay inside the window.
- Confirm the taskbar, the title bar and `Lumina.exe` in Explorer show the new logo.

## 2. Settings Persistence

- Close Lumina.
- Reopen Lumina.
- Confirm the wizard does not reappear after disclaimer acceptance.
- Confirm `%APPDATA%/Lumina/settings.json` exists.

## 3. Scan Image

- Select a local disk image.
- Run Deep Scan.
- Confirm the status shows `Moteur natif rapide` when the helper is available.
- Confirm results contain real files only and no simulated/demo entries.

## 4. Scan Disk Or Volume

- Select a logical volume or physical source.
- Run Deep Scan.
- Confirm the status shows `Moteur compatible Python` when native image scanning is not applicable.
- Confirm the UI remains responsive during scan.

## 5. Quick Scan

- Run Quick Scan on an NTFS-compatible source.
- Confirm results have `source=mft` metadata provenance.
- Run Quick Scan on a FAT32 USB stick or camera card (FAT16/FAT12 too).
- Confirm results carry the original names and folders, a `FAT32`/`FAT16` badge, and a `Modifié` date in the detail panel.
- Run Quick Scan on a whole-disk image (`.img` from section 8) of a disk with several partitions.
- Confirm paths start with `Partition N (FAT32)` / `Partition N (NTFS)` and that extraction recreates those folders.
- Run Quick Scan on an unsupported source.
- Confirm Lumina shows `Scan rapide non disponible pour cette source` and does not show fake results.

## 6. Cancel Scan

- Start a deep scan.
- Click cancel.
- Confirm Lumina returns safely without a crash.

## 7. Extraction Safety

- Select one or more recovered files.
- Try recovering to the detected source volume.
- Confirm Lumina blocks extraction with `Vous ne pouvez pas récupérer sur le disque source`.
- Recover to a separate folder.
- Confirm the folder is created if missing.
- Confirm extracted files are written and the last folder is remembered.

## 8. Disk Imaging (old or fragile disk)

Reference case: IDE disk (e.g. Maxtor 2001) behind a USB-to-SATA/IDE adapter.

- Power the IDE disk with the adapter's 12 V brick (Molex); set the jumper to **Master**.
- Listen: if the disk clicks or beeps, unplug immediately and do not image it.
- Outils → **Créer une image disque**.
- Confirm the disk is listed as `Disque physique N — … · USB`, even when Windows gave it no letter.
- Confirm the system disk is labelled `DISQUE SYSTÈME` and asks for confirmation.
- Choose an image path on the source disk's own letter: confirm it is refused.
- Choose an image path on another disk and start.
- Confirm the sector map fills green, the speed is plausible (≈ 15–40 Mo/s for a 2001 IDE disk), and read errors appear in red/amber.
- Click **Arrêter** mid-way, close Lumina, reopen, pick the same image: confirm **Reprendre** continues instead of restarting.
- Unplug the adapter during a copy: confirm Lumina reports that the disk no longer answers (after at most 60 s) and that resuming works after replugging.
- When finished, click **Analyser cette image**: confirm the scan-mode dialog opens on the image and the scan runs (native engine in `auto`).
- Run **Scan Rapide** on the image first: the FAT32/NTFS partitions of the disk are read, files come back with their names and folders (deleted ones marked `DEL`).
- Then run **Scan Complet**: confirm files already named by the filesystem are not listed a second time as `f0000xxx.jpg`.
- Recover a few photos and a video: confirm they open, keep their folder tree, and that two files with the same name do not overwrite each other (`name (2).jpg`).
- If the disk held camera videos from before ~2005 (`.MOV`, QuickTime): confirm Scan Complet lists them as `MOV` with integrity 100 and that the recovered files play in VLC. They must not also appear as hundreds of separate JPG frames.
- Camera photos: the recovered JPGs must open in full (not only the small EXIF thumbnail at the top), and no tiny thumbnail JPG or `TIFF` file must appear next to each photo.
- Noise: on a disk full of photos/music/ZIPs, Scan Complet must not list thousands of `MP3`, `AAC` or `EXE` files that do not open. Every `EXE`/`DLL` listed must be a real Windows program; pictures inside `.doc` files and `Thumbs.db` must not be listed one by one.
- CLI equivalent: `python -m app.cli.main list-disks --physical`, then
  `python -m app.cli.main image \\.\PhysicalDrive1 D:\maxtor.img`.

## 9. Logs

- Open `logs/lumina.log`.
- Confirm scan engine, source, destination, recovered counts, and errors are logged.
- Confirm the app still launches if `logs` is temporarily read-only or unavailable.

## 10. Packaging

- Confirm `dist/Lumina.exe` exists.
- Confirm the bundle includes:
  - `native/lumina_scan/lumina_scan.exe`;
  - `app/plugins/carvers`;
  - `app/ui/styles.qss`;
  - `app/ui/assets/lumina.png` and the six `app/ui/assets/lumi/*.png`;
  - `lumina.ico`.

### Linux

- `python scripts/build.py`, then `python scripts/package.py deb appimage`.
- `python scripts/try_package.py /usr/bin/lumina` once the `.deb` is installed;
  `python scripts/try_package.py dist/*.AppImage` as a normal user.
- Start Lumina from the application menu: the password is asked by the system, the
  window opens, and the files in `~/.config/lumina` belong to the user.
- Refuse the password: Lumina says so and offers to continue without the rights.
- Recover to a folder of the scanned disk: refused, and nothing is created there.

### macOS (never tried on a real Mac yet)

- Open the `.dmg`, drag Lumina to Applications, allow it in the system settings.
- The password dialog appears, then the window opens as administrator.
- The start-up disk and a USB key are listed with their names.
- Scan a USB key. If macOS refuses to read a disk, give Lumina *Full Disk Access*.
- Recover to a folder of the scanned disk: refused.

### Signatures

- Windows: *Properties → Digital Signatures* on `Lumina.exe`.
- macOS: `spctl -a -vv /Applications/Lumina.app`.
- All files: `gh attestation verify <file> -R Louis765900/Lumina`.
