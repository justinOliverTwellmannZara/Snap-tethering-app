"""List every Mach-O file under a folder and check it can run on an Apple
Silicon Mac with the given macOS version (has an arm64 part, and its minimum
macOS is not newer than the target). Usage: macho_check.py <folder> <macOS major>
Exit 1 if anything would not run there."""
import os
import struct
import sys

CPU = {0x0100000C: "arm64", 0x01000007: "x86_64", 0x0200000C: "arm64_32"}


def ver(v):
    return (v >> 16, (v >> 8) & 0xFF)


def thin(f, off):
    f.seek(off)
    hdr = f.read(32)
    if len(hdr) < 32 or hdr[:4] != b"\xcf\xfa\xed\xfe":
        return None
    cputype, _sub, _ft, ncmds, sizeofcmds = struct.unpack("<iiIII", hdr[4:24])
    cmds = f.read(sizeofcmds)
    minos, p = None, 0
    for _ in range(ncmds):
        if p + 8 > len(cmds):
            break
        cmd, size = struct.unpack("<II", cmds[p:p + 8])
        if cmd == 0x32:  # LC_BUILD_VERSION
            minos = ver(struct.unpack("<I", cmds[p + 12:p + 16])[0])
        elif cmd == 0x24 and minos is None:  # LC_VERSION_MIN_MACOSX
            minos = ver(struct.unpack("<I", cmds[p + 8:p + 12])[0])
        p += max(size, 8)
    return CPU.get(cputype & 0xFFFFFFFF, hex(cputype & 0xFFFFFFFF)), minos


def slices(path):
    with open(path, "rb") as f:
        head = f.read(8)
        if len(head) < 8:
            return []
        if head[:4] == b"\xcf\xfa\xed\xfe":
            s = thin(f, 0)
            return [s] if s else []
        if head[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
            wide = head[3] == 0xBF
            n = struct.unpack(">I", head[4:8])[0]
            if not 0 < n < 16:
                return []  # a Java class file, not Mach-O
            out = []
            for i in range(n):
                if wide:
                    f.seek(8 + i * 32)
                    _c, _s, off = struct.unpack(">iiQ", f.read(16))
                else:
                    f.seek(8 + i * 20)
                    _c, _s, off = struct.unpack(">iiI", f.read(12))
                s = thin(f, off)
                if s:
                    out.append(s)
            return out
    return []


def main():
    root, target = sys.argv[1], int(sys.argv[2])
    bad, count = [], 0
    for d, _dirs, files in os.walk(root):
        for name in files:
            p = os.path.join(d, name)
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            try:
                sl = slices(p)
            except OSError:
                continue
            if not sl:
                continue
            count += 1
            arm = [m for a, m in sl if a == "arm64"]
            rel = os.path.relpath(p, root)
            if not arm:
                bad.append(f"{rel}: no Apple Silicon (arm64) code ({', '.join(a for a, _ in sl)})")
            elif arm[0] and arm[0] > (target, 99):
                bad.append(f"{rel}: needs macOS {arm[0][0]}.{arm[0][1]} or newer")
    print(f"checked {count} program file(s)")
    for b in bad:
        print("  PROBLEM:", b)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
