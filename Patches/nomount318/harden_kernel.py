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

STOCK_COMPILER_DEFAULT = os.environ.get(
    "STOCK_LINUX_COMPILER",
    "Android (6877366 based on r383902b1) clang version 11.0.2 "
    "(https://android.googlesource.com/toolchain/llvm-project "
    "b397f81060ce6d701042b782172ed13bee898b79)",
)
AUTO_SYNC = os.environ.get("AUTO_SYNC_STOCK_BANNER", "").lower() == "true"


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


def parse_banner(banner):
    """Parse localversion, user, host, compiler, and timestamp from a Linux banner."""
    m = re.match(
        r"^Linux version \d+\.\d+\.\d+(?P<localver>\S*) "
        r"\((?P<user>[^@) ]+)@(?P<host>[^) ]+)\) "
        r"\((?P<compiler>.+)\) "
        r"#\d+ (?:(?:SMP|PREEMPT|RT|DYNAMIC)\s+)*(?P<timestamp>.+)$",
        banner,
    )
    return m.groupdict() if m else None


def append_defconfig_flag(def_p, flag_name, kconfig_candidates, comment):
    s = open(def_p, encoding="utf-8").read()
    line = "%s=y" % flag_name
    if line in s:
        print("[-] %s already in defconfig" % flag_name)
        return
    sym = flag_name[len("CONFIG_"):] if flag_name.startswith("CONFIG_") else flag_name
    found = [
        p for p in kconfig_candidates
        if os.path.isfile(p) and sym in open(p, encoding="utf-8", errors="replace").read()
    ]
    if not found:
        print("[!] %s not available in checked Kconfig(s)" % flag_name)
        print("    checked: " + ", ".join(os.path.relpath(p, root) for p in kconfig_candidates))
        print("    -> skipped.")
        return
    if not s.endswith("\n"):
        s += "\n"
    s += "# %s\n%s\n" % (comment, line)
    open(def_p, "w", encoding="utf-8", newline="\n").write(s)
    print("[+] defconfig += %s   (verified against %s)" % (line, os.path.relpath(found[0], root)))


# ---------------------------------------------------------------- 0. Stock banner parse
def_p = os.path.join(root, defconfig)
if not os.path.isfile(def_p):
    raise SystemExit("FAIL: defconfig not found: %s" % def_p)

STOCK_COMPILER = STOCK_COMPILER_DEFAULT
banner = extract_stock_banner(boot_img) if (boot_img and os.path.isfile(boot_img)) else None
parsed = parse_banner(banner) if banner else None

if banner:
    print("[.] stock boot.img banner: %s" % banner)

if AUTO_SYNC and parsed:
    STOCK_COMPILER = parsed["compiler"]
    def_txt = open(def_p, encoding="utf-8").read()
    m_lv = re.search(r'^CONFIG_LOCALVERSION="([^"]*)"', def_txt, re.M)
    cfg_lv = m_lv.group(1) if m_lv else ""
    scm_lv = parsed["localver"]
    if cfg_lv and scm_lv.startswith(cfg_lv):
        scm_lv = scm_lv[len(cfg_lv):]
    if scm_lv:
        open(os.path.join(root, ".scmversion"), "w", encoding="utf-8", newline="\n").write(scm_lv)
        print("[+] auto-synced .scmversion -> %s" % scm_lv)
    gh_env = os.environ.get("GITHUB_ENV", "")
    if gh_env:
        with open(gh_env, "a", encoding="utf-8", newline="\n") as ef:
            ef.write("KBUILD_BUILD_USER=%s\n" % parsed["user"])
            ef.write("KBUILD_BUILD_HOST=%s\n" % parsed["host"])
            ef.write("KBUILD_BUILD_TIMESTAMP=%s\n" % parsed["timestamp"])
            if scm_lv:
                ef.write("KERNEL_LOCALVERSION=%s\n" % scm_lv)
    print("[+] auto-synced KBUILD_BUILD_* (%s@%s, %s)" % (
        parsed["user"], parsed["host"], parsed["timestamp"]))
elif banner:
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
elif boot_img and os.path.isfile(boot_img):
    print("[.] could not extract Linux version banner from %s, using pinned defaults" % boot_img)

# ---------------------------------------------------------------- 1. KSU & NoMount NOPRINTK
append_defconfig_flag(
    def_p,
    "CONFIG_KSU_NOPRINTK",
    [
        os.path.join(root, "drivers/kernelsu/Kconfig"),
        os.path.join(root, "KernelSU/kernel/Kconfig"),
        os.path.join(root, "KernelSU-Next/kernel/Kconfig"),
    ],
    "Silence all KernelSU dmesg logging (fingerprint reduction)",
)
append_defconfig_flag(
    def_p,
    "CONFIG_NOMOUNT_NOPRINTK",
    [
        os.path.join(root, "fs/nomount/Kconfig"),
        os.path.join(root, "NoMount/kernel/src/Kconfig"),
    ],
    "Silence all NoMount dmesg logging (fingerprint reduction)",
)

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

print("OK")
