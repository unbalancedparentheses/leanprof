#!/usr/bin/env python3
"""Build a chunked, lazy-loaded static profile site for a Lean project of any size
(from Batteries' 195 modules to all ~8,555 modules of Mathlib).

    python3 scripts/publish-site.py [options] PROJECT_DIR OUT_DIR

Each batch of modules is profiled with `leanprof elab` and written immediately to
`OUT_DIR/modules/<RelPath>.json` plus a tiny batch summary in `--work-dir`, so:
  - Peak Python RAM stays bounded even for 8,555+ modules.
  - Interrupted runs resume from the last completed batch automatically.
  - Every module keeps its own full declarations, exact tactic/term ranges,
    repeated operations, unfolded definitions, and source snippets.
  - `leanprof html --site OUT_DIR --prebuilt-chunks` stamps out `OUT_DIR/index.html`
    using the exact viewer assets compiled into `leanprof`.

Example (Batteries):
    python3 scripts/publish-site.py --roots Batteries --title "Batteries v4.35.0" ../batteries site-batteries

Example (all ~8,555 files of Mathlib, after `lake exe cache get`):
    python3 scripts/publish-site.py --roots Mathlib --jobs 12 --batch-size 40 \
        --title "Mathlib v4.35.0 (all modules)" ../mathlib4 site-mathlib
"""
import argparse
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import time


RANGE_RE = re.compile(r"^(.*\.lean):(\d+):(\d+)-(\d+):(\d+)$")
POS_RE = re.compile(r"^(.*\.lean):(\d+)$")


def drop_field(obj, key):
    if isinstance(obj, dict):
        return {k: drop_field(v, key) for k, v in obj.items() if k != key}
    if isinstance(obj, list):
        return [drop_field(x, key) for x in obj]
    return obj


def file_of_pos(s):
    if not isinstance(s, str):
        return ""
    idx = s.find(".lean:")
    return s[: idx + 5] if idx >= 0 else s


# The elab report layout this script reads from `leanprof elab` and writes for `leanprof html`
# (`Leanprof.Contract.elabReportVersion`, schemas/elab.schema.json): costs named `total`, `elab`,
# `kernel`, `compile`, `lint`, in the report's `unit`.
ELAB_VERSION = 4
ELAB_SCHEMA = {"name": "leanprof.elab", "version": 2}


def chunk_rel_path(file_path):
    parts = [p for p in file_path.replace("\\", "/").split("/") if p and p not in (".", "..")]
    joined = "/".join(parts)
    if joined.endswith(".lean"):
        joined = joined[:-5]
    return (joined or "module") + ".json"


def extract_sources(project_dir, rel_file, scopes, ranges, context=4, max_lines=5000):
    full_path = os.path.join(project_dir, rel_file)
    if not os.path.isfile(full_path):
        return {}
    try:
        with open(full_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().split("\n")
    except OSError:
        return {}
    nlines = len(lines)
    keep = set()

    def add_span(lo, hi):
        a = max(1, lo - context)
        b = min(nlines, hi + context)
        for k in range(a, b + 1):
            keep.add(k)

    for sc in scopes:
        m = POS_RE.match(sc.get("pos") or "")
        if m:
            ln = int(m.group(2))
            add_span(ln, ln + max(context, 12))
    for r in ranges:
        m = RANGE_RE.match(r.get("range") or "")
        if m:
            l1, l2 = int(m.group(2)), int(m.group(4))
            add_span(l1, min(l2, l1 + 60))
        else:
            m2 = POS_RE.match(r.get("pos") or "")
            if m2:
                ln = int(m2.group(2))
                add_span(ln, ln)

    out = {}
    for k in sorted(keep)[:max_lines]:
        t = lines[k - 1]
        out[str(k)] = (t[:400] + "…") if len(t) > 400 else t
    return out


def discover_files(project_dir, roots, files_list):
    if files_list:
        out = []
        with open(files_list, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                # accept either "Mathlib/Foo.lean" or "<num> Mathlib/Foo.lean" (modules.txt format)
                parts = s.split()
                cand = parts[-1]
                if os.path.isfile(os.path.join(project_dir, cand)):
                    out.append(cand)
        return sorted(set(out))

    search_roots = [r.strip() for r in roots.split(",") if r.strip()] if roots else ["."]
    found = []
    for root in search_roots:
        base = os.path.join(project_dir, root)
        if os.path.isfile(base) and base.endswith(".lean"):
            found.append(os.path.relpath(base, project_dir).replace("\\", "/"))
            continue
        if not os.path.isdir(base):
            continue
        for dp, dns, fns in os.walk(base):
            dns[:] = sorted(d for d in dns if d not in (".lake", ".git", "build", "node_modules"))
            for fn in sorted(fns):
                if not fn.endswith(".lean"):
                    continue
                rel = os.path.relpath(os.path.join(dp, fn), project_dir).replace("\\", "/")
                if rel == "lakefile.lean":
                    continue
                found.append(rel)
    return sorted(set(found))


def process_batch(idx, total_batches, batch_files, args, project_dir, out_dir, work_dir, total_files):
    ckpt = os.path.join(work_dir, f"batch-{idx:05d}.done.json")
    if not args.fresh and os.path.isfile(ckpt):
        with open(ckpt, "r", encoding="utf-8") as f:
            done = json.load(f)
        # a checkpoint of another report layout (an earlier leanprof) is profiled again,
        # its module chunks with it
        if done.get("version") == ELAB_VERSION:
            return done, 0.0, True

    raw_out = os.path.join(work_dir, f"batch-{idx:05d}.raw.json")
    cmd = [args.leanprof, "elab", "--jobs", str(args.jobs), "--out", raw_out]
    if not args.build:
        cmd.append("--no-build")
    if not args.no_heartbeats:
        cmd.append("--heartbeats")
    cmd.extend(batch_files)

    t0 = time.monotonic()
    res = subprocess.run(cmd, cwd=project_dir, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    dt = time.monotonic() - t0
    if res.returncode != 0 or not os.path.isfile(raw_out):
        sys.stderr.write(f"Batch {idx + 1}/{total_batches} failed (exit {res.returncode}):\n{res.stderr[-1500:]}\n")
        raise RuntimeError(f"leanprof elab failed on batch {idx + 1}")

    with open(raw_out, "r", encoding="utf-8") as f:
        data = drop_field(json.load(f), "path")
    try:
        os.remove(raw_out)
    except OSError:
        pass
    if data.get("version") != ELAB_VERSION:
        raise RuntimeError(f"{args.leanprof} wrote elab report version {data.get('version')}, "
                           f"this script reads version {ELAB_VERSION}: use the leanprof of this checkout")

    by_scopes = {}
    for s in data.get("scopes") or []:
        fp = file_of_pos(s.get("pos", ""))
        if fp:
            by_scopes.setdefault(fp, []).append(s)
    by_ranges = {}
    for r in data.get("ranges") or []:
        fp = file_of_pos(r.get("range") or r.get("pos") or "")
        if fp:
            by_ranges.setdefault(fp, []).append(r)

    file_infos = {x.get("file"): x for x in (data.get("files") or []) if x.get("file")}
    slim_inline = total_files > 400
    mod_dir = os.path.join(out_dir, "modules")
    compact_files = []

    seen_fps = []
    for fp in batch_files:
        if fp in file_infos or fp in by_scopes:
            seen_fps.append(fp)
    for fp in file_infos:
        if fp not in seen_fps:
            seen_fps.append(fp)

    for fp in seen_fps:
        info = file_infos.get(fp, {"file": fp, "module": fp})
        f_scopes = by_scopes.get(fp, [])
        f_ranges = by_ranges.get(fp, [])
        f_sources = extract_sources(project_dir, fp, f_scopes, f_ranges, context=args.context)
        rel = chunk_rel_path(fp)
        chunk_path = os.path.join(mod_dir, rel + (".gz" if args.gzip_chunks else ""))
        os.makedirs(os.path.dirname(chunk_path), exist_ok=True)
        chunk_obj = {
            "file": fp,
            "info": info,
            "scopes": f_scopes,
            "ranges": f_ranges,
            "sources": f_sources,
        }
        if len(seen_fps) == 1 and "tc_tree" in data:
            chunk_obj["tc_tree"] = data["tc_tree"]
        if args.gzip_chunks:
            with gzip.open(chunk_path, "wt", encoding="utf-8", compresslevel=9) as cf:
                json.dump(chunk_obj, cf, ensure_ascii=False, separators=(",", ":"))
        else:
            with open(chunk_path, "w", encoding="utf-8") as cf:
                json.dump(chunk_obj, cf, ensure_ascii=False, separators=(",", ":"))

        inline_info = dict(info)
        inline_info["decl_count"] = len(f_scopes)
        if slim_inline:
            inline_info.pop("repeated", None)
            inline_info.pop("unfolded", None)
        compact_files.append(inline_info)

    # Keep only the top scopes of this batch for the global index (full scopes are in modules/*.json)
    all_scopes = sorted(data.get("scopes") or [], key=lambda s: s.get("total", 0), reverse=True)
    top_scopes = all_scopes[: min(len(all_scopes), max(200, args.keep // 2))]

    summary = {
        "version": ELAB_VERSION,
        "unit": data.get("unit", "heartbeats"),
        "exact_ranges": bool(data.get("exact_ranges", False)),
        "provenance": data.get("provenance"),
        "files": compact_files,
        "scopes": top_scopes,
        "repeated": (data.get("repeated") or [])[: args.keep],
        "constants": (data.get("constants") or [])[: args.keep],
        "ranges_total": len(data.get("ranges") or []),
    }
    tmp_ckpt = ckpt + ".tmp"
    with open(tmp_ckpt, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_ckpt, ckpt)
    return summary, dt, False


def merge_summaries(summaries, keep):
    unit = "heartbeats"
    exact_ranges = False
    provenance = None
    files = []
    scopes = []
    rep_map = {}
    const_map = {}
    ranges_total = 0

    for s in summaries:
        if s.get("unit"):
            unit = s["unit"]
        if s.get("exact_ranges"):
            exact_ranges = True
        if provenance is None and s.get("provenance"):
            provenance = s["provenance"]
        files.extend(s.get("files") or [])
        scopes.extend(s.get("scopes") or [])
        ranges_total += int(s.get("ranges_total") or 0)
        for o in s.get("repeated") or []:
            k = (o.get("class", ""), o.get("op", ""))
            e = rep_map.get(k)
            if e:
                e["total"] += o.get("total", 0)
                e["count"] += o.get("count", 0)
                e["files"] = e.get("files", 1) + o.get("files", 1)
            else:
                rep_map[k] = dict(o)
        for c in s.get("constants") or []:
            k = (c.get("kind", ""), c.get("name", ""))
            e = const_map.get(k)
            if e:
                e["amount"] += c.get("amount", 0)
                e["count"] += c.get("count", 0)
                e["sites"] = e.get("sites", 0) + c.get("sites", 0)
            else:
                const_map[k] = dict(c)

    files.sort(key=lambda x: x.get("total", 0), reverse=True)
    scopes.sort(key=lambda x: x.get("total", 0), reverse=True)
    scopes = scopes[:keep]
    repeated = sorted(rep_map.values(), key=lambda x: x.get("total", 0), reverse=True)[:keep]
    constants = sorted(const_map.values(), key=lambda x: x.get("amount", 0), reverse=True)[:keep]

    # the files' costs added up, in `unit` (each file's `wall_ns` is its Lean process's wall time)
    total = sum(x.get("total", 0) for x in files)
    merged = {
        "schema": ELAB_SCHEMA,
        "version": ELAB_VERSION,
        "elab": True,
        "unit": unit,
        "exact_ranges": exact_ranges,
        "total": total,
        "files": files,
        "scopes": scopes,
        "ranges": [],
        "tactics": [],
        "repeated": repeated,
        "constants": constants,
        "ranges_total_site": ranges_total,
    }
    if provenance:
        merged["provenance"] = provenance
    return merged


def main():
    ap = argparse.ArgumentParser(description="Build a chunked static profile site for a Lean project.")
    ap.add_argument("--leanprof", default=shutil.which("leanprof") or ".lake/build/bin/leanprof")
    ap.add_argument("--roots", default="", help="Comma-separated source directories under PROJECT_DIR (default: all .lean files)")
    ap.add_argument("--files", default="", help="File listing relative .lean paths (one per line)")
    ap.add_argument("--jobs", type=int, default=min(12, os.cpu_count() or 4))
    ap.add_argument("--batch-size", type=int, default=40)
    ap.add_argument("--keep", type=int, default=1500)
    ap.add_argument("--context", type=int, default=4)
    ap.add_argument("--title", default="")
    ap.add_argument("--build", action="store_true", help="Allow Lake build (default passes --no-build)")
    ap.add_argument("--no-heartbeats", action="store_true", help="Use wall time instead of exact heartbeats")
    ap.add_argument("--work-dir", default="", help="Checkpoint directory (default: OUT_DIR/.work)")
    ap.add_argument("--fresh", action="store_true", help="Ignore existing checkpoints in --work-dir")
    ap.add_argument("--clean-work", action="store_true", help="Remove --work-dir after building the site")
    ap.add_argument("--gzip-chunks", action="store_true", help="Write modules/*.json.gz (~9x smaller for static hosting)")
    ap.add_argument("project", help="Path to the Lake project directory")
    ap.add_argument("out", help="Output directory for the static site")
    args = ap.parse_args()

    args.leanprof = os.path.abspath(args.leanprof)
    project_dir = os.path.abspath(args.project)
    out_dir = os.path.abspath(args.out)
    work_dir = os.path.abspath(args.work_dir) if args.work_dir else os.path.join(out_dir, ".work")

    if not os.path.isfile(args.leanprof):
        sys.exit(f"leanprof binary not found: {args.leanprof}")
    os.makedirs(os.path.join(out_dir, "modules"), exist_ok=True)
    os.makedirs(work_dir, exist_ok=True)

    all_files = discover_files(project_dir, args.roots, args.files)
    if not all_files:
        sys.exit(f"No .lean files found under {project_dir}")

    bs = max(1, args.batch_size)
    batches = [all_files[i : i + bs] for i in range(0, len(all_files), bs)]
    print(f"publish-site: {len(all_files)} modules in {len(batches)} batches (batch-size={bs}, jobs={args.jobs})")

    summaries = []
    done_files = 0
    t_start = time.monotonic()
    for i, batch in enumerate(batches):
        s, dt, cached = process_batch(i, len(batches), batch, args, project_dir, out_dir, work_dir, len(all_files))
        summaries.append(s)
        done_files += len(batch)
        tag = "cached" if cached else f"{dt:.1f}s"
        print(f"  [{i + 1}/{len(batches)}] {batch[0]} .. ({len(batch)} modules, {tag}, {done_files}/{len(all_files)})", flush=True)

    merged = merge_summaries(summaries, args.keep)
    summary_rel = os.path.join(".lake", "leanprof", "elab.json")
    summary_path = os.path.join(project_dir, summary_rel)
    os.makedirs(os.path.dirname(summary_path), exist_ok=True)
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, separators=(",", ":"))
    with gzip.open(os.path.join(out_dir, "summary.json.gz"), "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump(merged, f, ensure_ascii=False, separators=(",", ":"))

    html_cmd = [
        args.leanprof, "html",
        "--site", out_dir,
        "--prebuilt-chunks",
        "--keep", str(args.keep),
    ]
    if args.title:
        html_cmd.extend(["--title", args.title])
    html_cmd.append(summary_rel)
    subprocess.run(html_cmd, cwd=project_dir, check=True)

    # Privacy check on index.html and summary.json.gz
    home_bytes = os.path.expanduser("~").encode()
    for check_name in ("index.html", "summary.json.gz"):
        p = os.path.join(out_dir, check_name)
        raw = open(p, "rb").read()
        if check_name.endswith(".gz"):
            raw = gzip.decompress(raw)
        if home_bytes and home_bytes in raw:
            sys.exit(f"privacy check failed: {p} contains home path")

    mod_bytes = 0
    mod_count = 0
    for dp, _, fns in os.walk(os.path.join(out_dir, "modules")):
        for fn in fns:
            if fn.endswith(".json") or fn.endswith(".json.gz"):
                mod_count += 1
                mod_bytes += os.path.getsize(os.path.join(dp, fn))
    idx_bytes = os.path.getsize(os.path.join(out_dir, "index.html"))

    if args.clean_work:
        shutil.rmtree(work_dir, ignore_errors=True)

    total_dt = time.monotonic() - t_start
    print(f"publish-site: done in {total_dt:.1f}s -> {out_dir}/")
    print(f"  index.html: {idx_bytes // 1024} KiB")
    print(f"  modules/:   {mod_count} JSON chunks ({mod_bytes // 1024} KiB total)")
    print(f"  preview:    python3 -m http.server -d {out_dir} 8080")


if __name__ == "__main__":
    main()
