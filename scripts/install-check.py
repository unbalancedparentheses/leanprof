#!/usr/bin/env python3
"""The installer says when the release it fetches is older than the
documentation (issue #6).

    python3 scripts/install-check.py [LEANPROF]

`scripts/install.sh` installs the latest release by default. A release made
before a command existed (v0.1.0 has no `build-memory`) lacks commands the
documentation describes, and the installer used to say nothing. It now lists
the commands the documentation describes (those of `leanprof help` at its
revision) and warns, with the command that builds from source, when the
installed release lacks any.

Checks, with release archives made here (served with LEANPROF_DOWNLOAD, as the
release workflow does), whose `leanprof help` is that of v0.1.0 or of this
revision:

- the installer's list of documented commands is this revision's `leanprof help`;
- a release without `build-memory`: installed, with a warning naming it and
  `--source`;
- a release with every documented command: installed, no warning.
"""
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LP = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(ROOT, ".lake", "build", "bin", "leanprof")
INSTALL = os.path.join(ROOT, "scripts", "install.sh")

failures = 0


def check(what, ok, detail=""):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        failures += 1
        print("     " + str(detail)[:3000])


def commands(help_text):
    """The commands an overview (`leanprof help`) lists."""
    return [m.group(1) for m in re.finditer(r"^  ([a-z][a-z-]*)  ", help_text, re.M)]


def plat():
    """The installer's name for this platform."""
    s, m = platform.system(), platform.machine()
    return {("Darwin", "arm64"): "macos-arm64", ("Darwin", "x86_64"): "macos-x86_64",
            ("Linux", "x86_64"): "linux-x86_64", ("Linux", "amd64"): "linux-x86_64",
            ("Linux", "aarch64"): "linux-arm64", ("Linux", "arm64"): "linux-arm64"}[(s, m)]


def release(d, tag, help_text):
    """A release archive for this platform, in `d`, whose command prints `help_text`."""
    name = f"leanprof-{tag}-{plat()}"
    exe = os.path.join(d, "build", name, ".lake", "build", "bin", "leanprof")
    os.makedirs(os.path.dirname(exe))
    with open(exe, "w") as f:
        f.write("#!/bin/sh\ncat <<'EOF'\n" + help_text + "\nEOF\n")
    os.chmod(exe, 0o755)
    archive = os.path.join(d, name + ".tar.gz")
    with tarfile.open(archive, "w:gz") as t:
        t.add(os.path.join(d, "build", name), arcname=name)
    digest = hashlib.sha256(open(archive, "rb").read()).hexdigest()
    with open(os.path.join(d, "SHA256SUMS"), "w") as f:
        f.write(f"{digest}  {name}.tar.gz\n")


def install(d, tag):
    """`install.sh --release TAG`, piped as from curl, from the archives in `d`."""
    home = os.path.join(d, "home")
    env = dict(os.environ, LEANPROF_HOME=home, LEANPROF_DOWNLOAD="file://" + d)
    with open(INSTALL) as script:
        return subprocess.run(["sh", "-s", "--", "--release", tag, "--bin", os.path.join(d, "bin"), "--no-samply"],
                              stdin=script, env=env, capture_output=True, text=True)


current = subprocess.run([LP, "help"], capture_output=True, text=True).stdout
documented = re.search(r'^documented="([^"]*)"', open(INSTALL).read(), re.M)
check("the installer's documented commands are this revision's `leanprof help`",
      documented is not None and documented.group(1).split() == commands(current),
      (documented and documented.group(1), commands(current)))

# v0.1.0's overview: every command of this revision but build-memory
old = "\n".join(line for line in current.splitlines() if not line.startswith("  build-memory "))

d = tempfile.mkdtemp(prefix="leanprof-install.")
try:
    release(d, "v0.1.0", old)
    p = install(d, "v0.1.0")
    installed = os.path.exists(os.path.join(d, "bin", "leanprof"))
    check("a release older than the documentation is installed", p.returncode == 0 and installed, p.stderr)
    check("... with a warning naming the command it lacks",
          "older than the documentation" in p.stderr and "build-memory" in p.stderr, p.stderr)
    check("... and how to build from source", "--source" in p.stderr, p.stderr)
finally:
    shutil.rmtree(d, ignore_errors=True)

d = tempfile.mkdtemp(prefix="leanprof-install.")
try:
    release(d, "v9.9.9", current)
    p = install(d, "v9.9.9")
    check("a release with every documented command: installed, no warning",
          p.returncode == 0 and "older than the documentation" not in p.stderr, p.stderr)
finally:
    shutil.rmtree(d, ignore_errors=True)

print(f"install-check: {failures} failure(s)" if failures else "install-check: all passed")
sys.exit(1 if failures else 0)
