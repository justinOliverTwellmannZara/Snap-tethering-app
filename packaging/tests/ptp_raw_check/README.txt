Checks native_service/ptp_raw.py against libgphoto2's REAL structure definitions.
  git clone --depth 1 https://github.com/gphoto/libgphoto2 /tmp/lg2
  mkdir -p stub/libgphoto2 && echo '#include <endian.h>' > stub/libgphoto2/gphoto2-endian.h
  gcc -shared -fPIC -o harness.so harness.c -Istub -I/tmp/lg2/camlibs/ptp2 -I/tmp/lg2 \
      -I/tmp/lg2/libgphoto2_port -include stdint.h -include stddef.h
  python3 check.py     # layout offsets must match; a request, a NotLiveView answer, a bad pointer refused
