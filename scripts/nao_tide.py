"""High/low tide times near EEF Beach computed with NAOJ's NAO.99Jb regional ocean tide model.

Model & program: National Astronomical Observatory of Japan (NAOJ), NAO.99b tidal prediction system
  https://www.miz.nao.ac.jp/staffs/nao99/index_En.html
  Matsumoto, K., T. Takanezawa, and M. Ooe, Ocean Tide Models Developed by Assimilating
  TOPEX/POSEIDON Altimeter Data into Hydrodynamical Model: A Global Model and a Regional Model
  Around Japan, Journal of Oceanography, 56, 567-581, 2000.

What this does (needs gfortran; run on GitHub Actions):
  1. download naotidej + nao99Jb + nao99L into nao_work/ (cached by the workflow)
  2. set location / period / interval in the sample driver naotidej.f, compile, run
  3. read the 1-minute tide curve and pick the highs and lows
Raises an exception on any problem, so update_weather.py can fall back to tide736.net.
"""
import glob, os, re, shutil, subprocess, tarfile, urllib.request
from datetime import datetime, timedelta, timezone

LAT, LON = 26.35, 126.85        # just off EEF Beach (sea grid point of the 5-minute model)
FILES = ["naotidej000909.tar.gz", "nao99Jb.tar.gz", "nao99L.tar.gz"]
WORK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "nao_work")
JST = timezone(timedelta(hours=9))
UTC = timezone.utc


def log(*a):
    print("[nao]", *a, flush=True)


MIRRORS = [
    "https://www.miz.nao.ac.jp/rise/s/nao99/data/",
    "https://www.miz.nao.ac.jp/staffs/nao99/data/",
    "http://www.miz.nao.ac.jp/rise/s/nao99/data/",
    "http://www.miz.nao.ac.jp/staffs/nao99/data/",
]


def download(name, path):
    """curl over IPv4 with retries (GitHub runners have no IPv6; urllib can hang on it)."""
    errors = []
    for base in MIRRORS:
        url = base + name
        log("download", url)
        r = subprocess.run(["curl", "-4", "-fL", "--retry", "3", "--retry-delay", "5",
                            "--connect-timeout", "30", "--max-time", "600",
                            "-A", "en-resort-hotel-guide/1.0", "-o", path + ".part", url],
                           capture_output=True, text=True)
        if r.returncode == 0 and os.path.getsize(path + ".part") > 1000:
            os.replace(path + ".part", path)
            log("ok", name, os.path.getsize(path), "bytes")
            return
        errors.append("%s -> curl exit %d %s" % (url, r.returncode, r.stderr.strip()[-200:]))
    raise RuntimeError("download failed:\n" + "\n".join(errors))


def fetch_and_extract():
    os.makedirs(WORK, exist_ok=True)
    for name in FILES:
        path = os.path.join(WORK, name)
        if not os.path.exists(path):
            download(name, path)
        mark = path + ".done"
        if not os.path.exists(mark):
            with tarfile.open(path) as t:
                t.extractall(WORK)
            open(mark, "w").close()


def find_driver():
    hits = [p for p in glob.glob(os.path.join(WORK, "**", "naotidej.f"), recursive=True)]
    if not hits:
        raise RuntimeError("naotidej.f not found in " + WORK)
    return hits[0]


def link_models(prog_dir):
    """README: make links to the model directories from the program directory."""
    for entry in os.listdir(WORK):
        src = os.path.join(WORK, entry)
        dst = os.path.join(prog_dir, entry)
        if os.path.isdir(src) and os.path.abspath(src) != os.path.abspath(prog_dir) and not os.path.exists(dst):
            os.symlink(src, dst)
            log("link", entry)


def set_param(src, name, value):
    """Replace the first fixed-form assignment `name = ...` in the main program."""
    head_end = re.search(r"(?im)^\s{6,}end\s*$", src)
    head = src[: head_end.start()] if head_end else src
    pat = re.compile(r"(?im)^(\s{6,})(%s)(\s*=\s*)([^!\n]*)" % re.escape(name))
    m = pat.search(head)
    if not m:
        raise RuntimeError("parameter not found in driver: " + name)
    return src[: m.start()] + m.group(1) + name + " = " + value + src[m.end():]


def dump(drv, prog_dir):
    """Print the package layout and the sample driver so the patch rules can be fixed."""
    print("----- files in", prog_dir, "-----")
    for f in sorted(os.listdir(prog_dir)):
        print("  ", f)
    print("----- first 150 lines of", os.path.basename(drv), "-----")
    for i, line in enumerate(open(drv, encoding="latin-1").read().splitlines()[:150], 1):
        print("%4d|%s" % (i, line.replace("\t", "<TAB>")))
    print("----- end -----", flush=True)


def run(start_utc, end_utc, outfile="nao_out.dat"):
    fetch_and_extract()
    drv = find_driver()
    prog_dir = os.path.dirname(drv)
    link_models(prog_dir)

    src = open(drv, encoding="latin-1").read()
    params = {
        "x": "%.4fd0" % LON, "y": "%.4fd0" % LAT,
        "iyear1": str(start_utc.year), "imon1": str(start_utc.month), "iday1": str(start_utc.day),
        "ihour1": str(start_utc.hour), "imin1": str(start_utc.minute),
        "iyear2": str(end_utc.year), "imon2": str(end_utc.month), "iday2": str(end_utc.day),
        "ihour2": str(end_utc.hour), "imin2": str(end_utc.minute),
        "dt": "1.d0", "itmode": "2", "lpmode": "1", "outfile": "'%s'" % outfile,
    }
    try:
        for k, v in params.items():
            src = set_param(src, k, v)
    except RuntimeError:
        dump(drv, prog_dir)
        raise
    run_src = os.path.join(prog_dir, "naotidej_run.f")
    open(run_src, "w", encoding="latin-1").write(src)

    exe = os.path.join(prog_dir, "naotidej_run")
    cmd = ["gfortran", "-std=legacy", "-O2", "-o", exe, run_src]
    others = [f for f in glob.glob(os.path.join(prog_dir, "*.f"))
              if os.path.basename(f) not in ("naotidej.f", "naotidej_run.f")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 and others:  # subroutines may live in separate files
        r = subprocess.run(cmd + others, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("compile failed:\n" + r.stderr[-2000:])

    out_path = os.path.join(prog_dir, outfile)
    if os.path.exists(out_path):
        os.remove(out_path)
    r = subprocess.run([exe], cwd=prog_dir, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not os.path.exists(out_path):
        raise RuntimeError("run failed:\n" + (r.stdout + r.stderr)[-2000:])
    return parse(out_path, start_utc)


def parse(path, start_utc):
    """Columns: elapsed days, total tide (cm), short-period, long-period, date, MJD, lon, lat."""
    series = []
    for line in open(path, encoding="latin-1"):
        parts = line.split()
        try:
            days, cm = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            continue  # header
        series.append((start_utc + timedelta(days=days), cm))
    if len(series) < 600:
        raise RuntimeError("too few output rows: %d" % len(series))
    if max(abs(c) for _, c in series) < 1e-6:
        raise RuntimeError("tide is all zero (location on land?)")
    return series


def extremes(series, window=30):
    """Local highs/lows on a 1-minute curve; returns [(datetime_jst, cm, is_high)]."""
    out = []
    vals = [c for _, c in series]
    for i in range(window, len(series) - window):
        seg = vals[i - window: i + window + 1]
        v = vals[i]
        if v == max(seg) and v > vals[i - 1]:
            out.append((series[i][0].astimezone(JST), v, True))
        elif v == min(seg) and v < vals[i - 1]:
            out.append((series[i][0].astimezone(JST), v, False))
    return out


def tides(now_jst, datum_cm=115.0, days=3):
    """{date: {"high": [{"t","cm"}], "low": [...]}} for `days` days from today (JST).
    Model heights are relative to mean sea level; datum_cm is added so the numbers look like a tide table."""
    d0 = now_jst.replace(hour=0, minute=0, second=0, microsecond=0)
    start = (d0 - timedelta(hours=2)).astimezone(UTC)
    end = (d0 + timedelta(days=days, hours=2)).astimezone(UTC)
    out = {}
    for t, cm, hi in extremes(run(start, end)):
        if not (d0 <= t < d0 + timedelta(days=days)):
            continue
        day = out.setdefault(t.strftime("%Y-%m-%d"), {"high": [], "low": []})
        day["high" if hi else "low"].append({"t": t.strftime("%H:%M"), "cm": round(cm + datum_cm)})
    if not out:
        raise RuntimeError("no highs/lows found")
    log("ok", {d: len(v["high"]) + len(v["low"]) for d, v in out.items()})
    return out


if __name__ == "__main__":  # manual test: python scripts/nao_tide.py
    import json
    print(json.dumps(tides(datetime.now(JST)), ensure_ascii=False, indent=1))
