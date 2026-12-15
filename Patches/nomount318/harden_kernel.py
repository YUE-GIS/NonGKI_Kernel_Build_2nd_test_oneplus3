#!/usr/bin/env python3
"""Reduce kernel fingerprints before build.

1. Enable CONFIG_KSU_NOPRINTK so KernelSU emits no dmesg logging at all.
   Implemented in kernel/kernel_includes.h: all pr_*/printk become no-ops.
2. Pin LINUX_COMPILER in scripts/mkcompile_h to the stock clang string, so
   /proc/version matches the vendor kernel instead of exposing the build GCC.

Usage: harden_kernel.py <kernel-root> <defconfig-path-relative-to-root>
"""
import os
import re
import sys
import zlib

root = sys.argv[1] if len(sys.argv) > 1 else "."
defconfig = sys.argv[2] if len(sys.argv) > 2 else "arch/arm64/configs/lineageos_oneplus3_defconfig"
boot_img = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else ""

STOCK_COMPILER = os.environ.get(
    "STOCK_LINUX_COMPILER",
    "Android (6877366 based on r383902b1) clang version 11.0.2 "
    "(https://android.googlesource.com/toolchain/llvm-project "
    "b397f81060ce6d701042b782172ed13bee898b79)",
)


def extract_stock_banner(img_path):
    """Best-effort extraction of 'Linux version ...' from a boot.img's gzipped kernel."""
    data = open(img_path, "rb").read()
    pos = 0
    banner_re = re.compile(rb"Linux version [^\x00\n]{20,300}")
    while True:
        idx = data.find(b"\x1f\x8b\x08", pos)
        if idx == -1:
            return None
        try:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = d.decompress(data[idx:]) + d.flush()
        except Exception:
            pos = idx + 3
            continue
        m = banner_re.search(raw)
        if m:
            return m.group(0).decode("utf-8", errors="replace").strip()
        pos = idx + 3


# ---------------------------------------------------------------- 1. KSU NOPRINTK
def_p = os.path.join(root, defconfig)
if not os.path.isfile(def_p):
    raise SystemExit("FAIL: defconfig not found: %s" % def_p)

s = open(def_p, encoding="utf-8").read()
if "CONFIG_KSU_NOPRINTK=y" in s:
    print("[-] CONFIG_KSU_NOPRINTK already in defconfig")
else:
    kconfig_candidates = [
        os.path.join(root, "drivers/kernelsu/Kconfig"),
        os.path.join(root, "KernelSU/kernel/Kconfig"),
        os.path.join(root, "KernelSU-Next/kernel/Kconfig"),
    ]
    found = [p for p in kconfig_candidates if os.path.isfile(p) and "KSU_NOPRINTK" in open(p, encoding="utf-8", errors="replace").read()]
    if not found:
        # Only backslashxx/KernelSU (xxksu) exposes CONFIG_KSU_NOPRINTK.
        # rsuntk / SukiSU-Ultra / KernelSU-Next do not, so appending the symbol
        # would just be dropped by olddefconfig. Degrade to a warning instead of
        # failing the build, so that switching KSU forks stays possible.
        print("[!] CONFIG_KSU_NOPRINTK not available in this KSU fork's Kconfig")
        print("    checked: " + ", ".join(os.path.relpath(p, root) for p in kconfig_candidates))
        print("    -> skipped. KSU dmesg logging will remain on this build.")
    else:
        if not s.endswith("\n"):
            s += "\n"
        s += "# Silence all KernelSU dmesg logging (fingerprint reduction)\nCONFIG_KSU_NOPRINTK=y\n"
        open(def_p, "w", encoding="utf-8", newline="\n").write(s)
        print("[+] defconfig += CONFIG_KSU_NOPRINTK=y   (verified against %s)" % os.path.relpath(found[0], root))

# ---------------------------------------------------------------- 2. LINUX_COMPILER
mk = os.path.join(root, "scripts/mkcompile_h")
if not os.path.isfile(mk):
    raise SystemExit("FAIL: scripts/mkcompile_h not found")

s = open(mk, encoding="utf-8").read()
old = "echo \\#define LINUX_COMPILER \\\"`$CC -v 2>&1 | grep ' version '`\\\""
# The stock compiler string contains bare parentheses, which the shell would
# reject as a syntax error at parse time. Wrap the whole thing in real double
# quotes and keep the inner ones escaped.
new = 'echo "#define LINUX_COMPILER \\"%s\\""' % STOCK_COMPILER

if new in s:
    print("[-] LINUX_COMPILER already pinned")
elif old in s:
    open(mk, "w", encoding="utf-8", newline="\n").write(s.replace(old, new))
    print("[+] LINUX_COMPILER pinned to stock clang string")
else:
    raise SystemExit("FAIL: LINUX_COMPILER anchor not found in scripts/mkcompile_h")

# ---------------------------------------------------------------- 3. Stock banner check
if boot_img and os.path.isfile(boot_img):
    banner = extract_stock_banner(boot_img)
    if banner:
        print("[.] stock boot.img banner: %s" % banner)
        expected = {
            "KERNEL_LOCALVERSION": os.environ.get("KERNEL_LOCALVERSION", ""),
            "KBUILD_BUILD_HOST": os.environ.get("KBUILD_BUILD_HOST", ""),
            "KBUILD_BUILD_TIMESTAMP": os.environ.get("KBUILD_BUILD_TIMESTAMP", ""),
            "STOCK_COMPILER": STOCK_COMPILER,
        }
        drifted = [k for k, v in expected.items() if v and v not in banner]
        if drifted:
            print("[!] WARNING: pinned fingerprint fields not found in stock boot.img: %s" % ", ".join(drifted))
        else:
            print("[+] pinned fingerprint matches stock boot.img banner")
    else:
        print("[.] could not extract Linux version banner from %s, skip check" % boot_img)

print("OK")
