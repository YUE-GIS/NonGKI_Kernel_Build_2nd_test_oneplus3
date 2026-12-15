#!/usr/bin/env python3
"""Disable Qualcomm DLOAD (900E) at compile time while preserving pstore/ramoops.

Why we keep CONFIG_MSM_DLOAD_MODE=y and patch download_mode=0 instead of
turning off CONFIG_MSM_DLOAD_MODE:
  In LineageOS 3.18 drivers/power/reset/msm-poweroff.c, disabling
  CONFIG_MSM_DLOAD_MODE compiles set_dload_mode() into an empty no-op, so
  msm_restart_probe() never calls scm_set_dload_mode(0, 0) to clear any
  TZ/TCSR DLOAD cookie left by the bootloader. Keeping CONFIG_MSM_DLOAD_MODE=y
  with `static int download_mode = 0;` ensures:
    1. At ~1.38s probe, set_dload_mode(0) actively clears IMEM + TZ SCM/TCSR
       DLOAD flags and scm_disable_sdi() immediately disables SDI.
    2. On panic/oops, msm_restart_prepare() evaluates `download_mode && ...`
       to 0 (never re-arming DLOAD) and CONFIG_MSM_PRESERVE_MEM=y forces
       PON_POWER_OFF_WARM_RESET so DRAM / console-ramoops survive.
    3. Disabling CONFIG_MSM_FORCE_WDOG_BITE_ON_PANIC stops do_msm_restart()
       from firing a hardware watchdog bite before warm PS_HOLD reset.
    4. Enabling CONFIG_PANIC_ON_OOPS=y ensures early oopses cleanly panic
       and auto-reboot (CONFIG_PANIC_TIMEOUT=5) into console-ramoops.

Usage: disable_dload_mode.py <kernel-root> <defconfig-path-relative-to-root>
"""
import os
import re
import sys

root = sys.argv[1] if len(sys.argv) > 1 else "."
defconfig = sys.argv[2] if len(sys.argv) > 2 else "arch/arm64/configs/lineageos_oneplus3_defconfig"


def patch_msm_poweroff(kroot):
    p = os.path.join(kroot, "drivers/power/reset/msm-poweroff.c")
    if not os.path.isfile(p):
        raise SystemExit("FAIL: %s not found" % p)

    text = open(p, encoding="utf-8").read()
    patched_line = "static int download_mode = 0; /* oneplus3: disable 900E DLOAD from boot */"
    if patched_line in text:
        print("[-] msm-poweroff.c already defaults download_mode = 0")
        return

    pattern = re.compile(r"^static int download_mode\s*=\s*1;", re.M)
    new_text, count = pattern.subn(patched_line, text, count=1)
    if count != 1:
        raise SystemExit(
            "FAIL: expected `static int download_mode = 1;` in %s" % p
        )

    open(p, "w", encoding="utf-8", newline="\n").write(new_text)
    print("[+] Patched drivers/power/reset/msm-poweroff.c: download_mode = 0")


def set_defconfig_option(text, sym, value):
    """Set CONFIG_<sym> to `y`, `<int>`, or None (`# CONFIG_<sym> is not set`)."""
    cfg = "CONFIG_%s" % sym
    target = ("# %s is not set" % cfg) if value is None else ("%s=%s" % (cfg, value))
    pat = re.compile(
        r"^(?:#\s*%s is not set|%s=.*)$" % (re.escape(cfg), re.escape(cfg)),
        re.M,
    )
    if pat.search(text):
        # Replace all existing occurrences with a single canonical line.
        replaced = [False]

        def _repl(_m):
            if not replaced[0]:
                replaced[0] = True
                return target
            return ""

        text = pat.sub(_repl, text)
    else:
        if not text.endswith("\n"):
            text += "\n"
        text += target + "\n"
    return text, target


def patch_defconfig(kroot, rel_defconfig):
    def_p = os.path.join(kroot, rel_defconfig)
    if not os.path.isfile(def_p):
        raise SystemExit("FAIL: defconfig not found: %s" % def_p)

    text = open(def_p, encoding="utf-8").read()
    desired = [
        # Keep MSM_DLOAD_MODE=y so set_dload_mode(0) + scm_disable_sdi() actively run.
        ("MSM_DLOAD_MODE", "y"),
        # Do NOT bite hardware watchdog on panic; use warm PS_HOLD reset for ramoops.
        ("MSM_FORCE_WDOG_BITE_ON_PANIC", None),
        # Preserve DRAM across warm reset + auto-reboot on oops/panic into pstore.
        ("MSM_PRESERVE_MEM", "y"),
        ("PANIC_TIMEOUT", "5"),
        ("PANIC_ON_OOPS", "y"),
        ("PSTORE", "y"),
        ("PSTORE_RAM", "y"),
        ("PSTORE_CONSOLE", "y"),
        ("PSTORE_PMSG", "y"),
    ]

    applied = []
    for sym, val in desired:
        text, line = set_defconfig_option(text, sym, val)
        applied.append(line)

    open(def_p, "w", encoding="utf-8", newline="\n").write(text)
    print("[+] Updated %s for warm-reset / pstore / no-900E:" % rel_defconfig)
    for line in applied:
        print("    %s" % line)


def main():
    patch_msm_poweroff(root)
    patch_defconfig(root, defconfig)
    print("OK")


if __name__ == "__main__":
    main()
