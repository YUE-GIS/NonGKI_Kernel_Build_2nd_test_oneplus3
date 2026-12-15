#!/usr/bin/env python3
"""Apply Linux 3.18 compatibility shims to KernelSU sources.

Currently handles:
- get_random_u32() (introduced in Linux 4.11; 3.18 provides get_random_int()).

Safe across all KernelSU forks (xxksu/RexxSU, rsuntk, SukiSU-Nova, BakaSU,
KernelSU-Next): skips cleanly when get_random_u32 is unused or already shimmed.

Usage: fix_ksu_318.py <kernel-root> [ksu-dir-name]
"""
import os
import re
import sys

SHIM_MARKER = "ksu_compat_get_random_u32"
SHIM_BLOCK = (
    "/* Linux 3.18: get_random_u32() is 4.11+, old kernels only have get_random_int() */\n"
    "#if LINUX_VERSION_CODE < KERNEL_VERSION(4, 11, 0)\n"
    "#include <linux/random.h>\n"
    "static inline u32 ksu_compat_get_random_u32(void)\n"
    "{\n"
    "    return (u32)get_random_int();\n"
    "}\n"
    "#define get_random_u32() ksu_compat_get_random_u32()\n"
    "#endif\n\n"
)


def find_ksu_kernel_dir(root, ksu_name):
    candidates = [
        os.path.join(root, "drivers/kernelsu"),
        os.path.join(root, ksu_name, "kernel"),
        os.path.join(root, "KernelSU/kernel"),
        os.path.join(root, "KernelSU-Next/kernel"),
    ]
    for path in candidates:
        if os.path.isdir(path):
            return path
    return None


def scan_ksu_tree(ksu_dir):
    uses_fn = False
    already_defined = False
    call_re = re.compile(r"\bget_random_u32\s*\(")
    def_re = re.compile(
        r"(#\s*define\s+get_random_u32\b|\bget_random_u32\s*\(\s*void\s*\)\s*\{|"
        + re.escape(SHIM_MARKER)
        + r")"
    )
    for dirpath, _, filenames in os.walk(ksu_dir, followlinks=True):
        for fn in filenames:
            if not fn.endswith((".c", ".h")):
                continue
            full = os.path.join(dirpath, fn)
            try:
                text = open(full, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            if def_re.search(text):
                already_defined = True
            if call_re.search(text):
                uses_fn = True
    return uses_fn, already_defined


def pick_target_header(ksu_dir):
    for rel in (
        "kernel_includes.h",
        "kernel_compat.h",
        "compat/kernel_compat.h",
        "include/ksu.h",
    ):
        full = os.path.join(ksu_dir, rel)
        if os.path.isfile(full):
            return full
    return None


def patch_rexxsu_pause_machine(ksu_dir, root):
    """Prevent master CPU preemption/migration while slave CPUs spin in IPI."""
    p = os.path.join(ksu_dir, "downstream/pause_machine.h")
    if not os.path.isfile(p):
        return
    text = open(p, encoding="utf-8", errors="replace").read()
    marker = "/* oneplus3: keep master non-preemptible while slaves spin in IPI */"
    if marker in text:
        print("[.] pause_machine.h already patched, skip.")
        return
    old = (
        "\tsmp_call_function(smp_hold_slaves, (void *)&ctx, false);\n"
        "\twhile (__atomic_load_n(&ctx.entered, __ATOMIC_ACQUIRE) != other_cpus)\n"
        "\t\tcpu_relax();\n"
        "\n"
        "\tresult = master_fn(master_arg);\n"
        "\n"
        "\t__atomic_store_n(&ctx.release, sync_free, __ATOMIC_RELEASE);\n"
        "\twhile (__atomic_load_n(&ctx.remaining, __ATOMIC_ACQUIRE) > 0)\n"
        "\t\tcpu_relax();\n"
    )
    new = (
        "\t" + marker + "\n"
        "\tpreempt_disable();\n"
        "\tsmp_call_function(smp_hold_slaves, (void *)&ctx, false);\n"
        "\twhile (__atomic_load_n(&ctx.entered, __ATOMIC_ACQUIRE) != other_cpus)\n"
        "\t\tcpu_relax();\n"
        "\n"
        "\tresult = master_fn(master_arg);\n"
        "\n"
        "\t__atomic_store_n(&ctx.release, sync_free, __ATOMIC_RELEASE);\n"
        "\twhile (__atomic_load_n(&ctx.remaining, __ATOMIC_ACQUIRE) > 0)\n"
        "\t\tcpu_relax();\n"
        "\tpreempt_enable();\n"
    )
    if old not in text:
        print("[.] pause_machine.h layout changed, skip preempt guard.")
        return
    open(p, "w", encoding="utf-8", newline="\n").write(text.replace(old, new, 1))
    print("[+] Patched %s: added preempt_disable/enable around IPI hold" % os.path.relpath(p, root))


def patch_rexxsu_preinit_double_disable(ksu_dir, root):
    """Avoid spawning two concurrent ksu_disable_preinit_branch kthreads on 3.18."""
    p = os.path.join(ksu_dir, "preinit/preinit.c")
    if not os.path.isfile(p):
        return
    text = open(p, encoding="utf-8", errors="replace").read()
    old = (
        '\t\tpr_info("preinit: kernel_execve: /system/bin/init with selinux_setup! \\n");\n'
        "\n"
        '\t\tkthread_run(ksu_disable_preinit_branch, nullptr, "kthread");\n'
        "\t} else {"
    )
    new = (
        '\t\tpr_info("preinit: kernel_execve: /system/bin/init with selinux_setup! \\n");\n'
        "\t\t/* oneplus3: avoid duplicate kthread_run (already called below) */\n"
        "\t} else {"
    )
    if "avoid duplicate kthread_run" in text:
        print("[.] preinit.c duplicate kthread_run already fixed, skip.")
        return
    if old not in text:
        print("[.] preinit.c duplicate kthread_run not present, skip.")
        return
    open(p, "w", encoding="utf-8", newline="\n").write(text.replace(old, new, 1))
    print("[+] Patched %s: removed duplicate kthread_run(ksu_disable_preinit_branch)" % os.path.relpath(p, root))


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    ksu_name = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else "KernelSU"

    ksu_dir = find_ksu_kernel_dir(root, ksu_name)
    if not ksu_dir:
        raise SystemExit("[!] KernelSU kernel directory not found under %s" % root)

    uses_fn, already_defined = scan_ksu_tree(ksu_dir)
    if already_defined:
        print("[.] get_random_u32 already shimmed in %s, skip." % os.path.relpath(ksu_dir, root))
    elif not uses_fn:
        print("[.] get_random_u32 not referenced in %s, skip." % os.path.relpath(ksu_dir, root))
    else:
        target = pick_target_header(ksu_dir)
        if not target:
            raise SystemExit("[!] get_random_u32 is used, but no compat header found in %s" % ksu_dir)

        text = open(target, encoding="utf-8").read()
        if SHIM_MARKER in text:
            print("[.] already patched %s, skip." % os.path.relpath(target, root))
        else:
            anchor = "#ifndef __ro_after_init"
            if anchor in text:
                patched = text.replace(anchor, SHIM_BLOCK + anchor, 1)
            else:
                idx = text.rfind("#endif")
                if idx == -1:
                    patched = text + ("\n" if not text.endswith("\n") else "") + SHIM_BLOCK
                else:
                    patched = text[:idx] + "\n" + SHIM_BLOCK + text[idx:]

            open(target, "w", encoding="utf-8", newline="\n").write(patched)
            print("[+] get_random_u32 compat inserted into %s" % os.path.relpath(target, root))

    patch_rexxsu_pause_machine(ksu_dir, root)
    patch_rexxsu_preinit_double_disable(ksu_dir, root)


if __name__ == "__main__":
    main()
