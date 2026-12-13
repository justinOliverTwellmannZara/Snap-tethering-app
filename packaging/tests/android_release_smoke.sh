#!/bin/bash
# The optimised release build on the emulator: installs, opens, connects to the
# stand-in device and receives a new shot. Usage: android_release_smoke.sh <out dir>
set -u
OUT="$1"; mkdir -p "$OUT/screens"
APK=android/app/build/outputs/apk/release/app-release-unsigned.apk
BT="$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -n 1)"
# a throwaway key, only for this test (the real APK is signed elsewhere)
rm -f /tmp/smoke.jks
keytool -genkeypair -keystore /tmp/smoke.jks -storetype PKCS12 -alias smoke -keyalg RSA -keysize 2048 -validity 2 \
    -storepass smokepass -keypass smokepass -dname "CN=Snap smoke test" >/dev/null 2>&1 || exit 1
"$BT/apksigner" sign --ks /tmp/smoke.jks --ks-pass pass:smokepass --ks-key-alias smoke \
    --out /tmp/release-test.apk "$APK" || exit 1
adb uninstall app.snap.tether >/dev/null 2>&1
adb install -r /tmp/release-test.apk || exit 1
adb logcat -c
adb shell am start -n app.snap.tether/.MainActivity --es connect 10.0.2.2:8000
sleep 15
curl -s "http://127.0.0.1:8000/test/shoot?name=DSC_0777.JPG"
ok=no
for i in $(seq 1 30); do
    sleep 2
    if adb shell content query --uri content://media/external/images/media --projection _display_name \
        | grep -q "DSC_0777.JPG"; then ok=yes; break; fi
done
sleep 3
adb exec-out screencap -p > "$OUT/screens/90-release-build-received.png"
adb logcat -d > "$OUT/logcat-release.txt"
crash=no
grep -q "FATAL EXCEPTION" "$OUT/logcat-release.txt" && grep -A3 "FATAL EXCEPTION" "$OUT/logcat-release.txt" | grep -q "app.snap.tether" && crash=yes
echo "release build: received a new shot: $ok; crash: $crash"
[ "$ok" = yes ] && [ "$crash" = no ]
