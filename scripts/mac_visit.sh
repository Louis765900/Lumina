#!/bin/bash
# Use Lumina on a throwaway Mac (GitHub's) the way a new user would, with a
# screenshot of each step in ./visit. Never run it on your own Mac: it adds an
# administrator account whose password is written below.
#
#   scripts/mac_visit.sh Lumina-2.0.0-x86_64.dmg
set -u
[ "${GITHUB_ACTIONS:-}" = "true" ] || { echo "Only for GitHub's machines"; exit 1; }
DMG="$1"
OUT="$PWD/visit"
ADMIN="visiteur"
PASSWORD="lumina-essai"
FAILED=0
mkdir -p "$OUT"

shot() { screencapture -x "$OUT/$1.png" && sips -Z 1600 "$OUT/$1.png" > /dev/null; }
ok() { echo "OK    $1" | tee -a "$OUT/report.txt"; }
bad() { echo "FAIL  $1" | tee -a "$OUT/report.txt"; FAILED=1; }
check() { local name="$1"; shift; if "$@"; then ok "$name"; else bad "$name"; fi; }
ui() { osascript -e "tell application \"System Events\" to $1" 2>&1; }

sudo sysadminctl -addUser "$ADMIN" -password "$PASSWORD" -admin

echo "== Install from the .dmg"
hdiutil attach "$DMG" -nobrowse -mountpoint /tmp/dmg > /dev/null
ls -la /tmp/dmg
cp -R /tmp/dmg/Lumina.app /Applications/
hdiutil detach /tmp/dmg > /dev/null
PROGRAM=/Applications/Lumina.app/Contents/MacOS/Lumina
check "signature is intact" codesign --verify --deep --strict /Applications/Lumina.app
spctl -a -vv /Applications/Lumina.app 2>&1 | tee -a "$OUT/report.txt"

echo "== First launch of a downloaded copy"
xattr -r -w com.apple.quarantine "0081;00000000;Safari;" /Applications/Lumina.app
open /Applications/Lumina.app &
sleep 12
shot 01-gatekeeper
# "Done": the button that Return presses puts Lumina in the trash.
ui 'tell process "CoreServicesUIAgent" to click button "Done" of window 1'
sleep 2
pkill -x CoreServicesUIAgent
check "Lumina is still installed" test -x "$PROGRAM"
# What "Open Anyway" does in the system settings.
xattr -dr com.apple.quarantine /Applications/Lumina.app

echo "== Launch, then ask for the rights"
open /Applications/Lumina.app
sleep 8
shot 02-rights
check "starts without the rights" pgrep -x Lumina
ui 'tell process "Lumina" to set frontmost to true'
ui 'key code 36'
sleep 6
shot 03-password
ui 'key code 48 using shift down'  # back to the account name
ui 'keystroke "a" using command down'
ui "keystroke \"$ADMIN\""
ui 'key code 48'
ui "keystroke \"$PASSWORD\""
sleep 1
ui 'key code 36'
sleep 10
shot 04-after-password
ps axo user,pid,args | grep "[M]acOS/Lumina" | tee "$OUT/processes.txt"
if grep -q "^root" "$OUT/processes.txt"; then
  ok "the password window gives the rights"
else
  bad "the password window gives the rights"
  pkill -x Lumina
  # Same command as after the password, to see the rest anyway.
  sudo "$PROGRAM" --elevated LUMINA_UID="$(id -u)" > "$OUT/elevated.log" 2>&1 &
  sleep 10
fi
shot 05-setup
ui 'tell process "Lumina" to get entire contents of window 1' > "$OUT/setup-elements.txt"
ui 'tell process "Lumina" to click (first checkbox of window 1 whose name contains "compris")'
sleep 1
ui 'tell process "Lumina" to click (first button of window 1 whose name is "Continuer")'
sleep 8
shot 06-home
check "the administrator window stays open" pgrep -x Lumina
ls -laR "$HOME/Library/Application Support/Lumina" "$HOME/Library/Logs/Lumina" | tee "$OUT/files.txt"
sudo pkill -x Lumina
cp "$HOME/Library/Logs/Lumina/"*.log "$OUT/" 2>/dev/null

echo "== Recover from disks made by macOS"
mkdir -p /tmp/photos
i=0
find /System/Library -name "*.heic" -size +200k 2>/dev/null | head -6 | while read -r picture; do
  i=$((i + 1))
  sips -Z 1800 -s format jpeg "$picture" --out "/tmp/photos/photo-$i.jpg" > /dev/null 2>&1
done
ls -la /tmp/photos
for format in "MS-DOS FAT32" ExFAT HFS+ HFS+J APFS; do
  name="${format##* }"; name="${name//+/P}"
  hdiutil create -size 64m -fs "$format" -volname "LUM$name" "/tmp/$name.dmg" > /dev/null
  disk="$(hdiutil attach "/tmp/$name.dmg" | awk '/^\/dev/ {print $1; exit}')"
  volume="/Volumes/LUM$name"
  mkdir "$volume/Vacances"
  cp /tmp/photos/*.jpg "$volume/Vacances/"
  sync; sleep 2
  rm "$volume/Vacances/photo-1.jpg"
  sync; sleep 3
  # Nothing may be written on the disk to recover.
  sudo "$PROGRAM" recover "$disk" --files /dev/null --output "$volume/interdit" > /dev/null 2>&1
  sudo "$PROGRAM" scan "$disk" --mode quick --output "$volume/interdit" --quiet > /dev/null 2>&1
  if [ -e "$volume/interdit" ]; then bad "$name: source disk refused"; else ok "$name: source disk refused"; fi
  sudo "$PROGRAM" scan "$disk" --mode deep --output "/tmp/out-$name" --quiet \
    > /dev/null 2> "$OUT/scan-$name.log"
  (cd "/tmp/out-$name" 2>/dev/null && find . -type f) | tee "$OUT/found-$name.txt"
  for photo in /tmp/photos/*.jpg; do
    sum="$(shasum -a 256 < "$photo")"
    state="missing"
    while read -r found; do
      [ "$(sudo cat "/tmp/out-$name/$found" | shasum -a 256)" = "$sum" ] && state="found" && break
    done < "$OUT/found-$name.txt"
    label="$name: $(basename "$photo")"
    [ "$(basename "$photo")" = photo-1.jpg ] && label="$label (deleted)"
    if [ $state = found ]; then ok "$label"; else bad "$label"; fi
    # FAT forgets the first letter of a deleted name; HFS+ without a journal
    # writes over the whole name.
    case "$label" in "FAT32: "*deleted* | "HFSP: "*deleted*) continue ;; esac
    check "$label keeps its name" grep -q "Vacances/$(basename "$photo")" "$OUT/found-$name.txt"
  done
  hdiutil detach "$disk" -force > /dev/null
  case "$name" in HFS*) gzip -c "/tmp/$name.dmg" > "$OUT/$name.dmg.gz" ;; esac
done
cat "$OUT/report.txt"
exit $FAILED
