"""High/low tide times near EEF Beach computed with NAOJ's NAO.99Jb regional ocean tide model.

Model & program: National Astronomical Observatory of Japan (NAOJ), NAO.99b tidal prediction system
  https://www.miz.nao.ac.jp/staffs/nao99/index_En.html
  Matsumoto, K., T. Takanezawa, and M. Ooe, Ocean Tide Models Developed by Assimilating
  TOPEX/POSEIDON Altimeter Data into Hydrodynamical Model: A Global Model and a Regional Model
  Around Japan, Journal of Oceanography, 56, 567-581, 2000.

What this does (needs gfortran; run on GitHub Actions):
  1. download naotidej + nao99Jb + nao99L into nao_work/ (cached by the workflow)
  2. compile a small driver (eeftide.f) with the library naotidej.f and run it off EEF Beach
  3. read the 1-minute tide curve and pick the highs and lows
Raises an exception on any problem, so update_weather.py can fall back to tide736.net.
"""
import glob, os, re, shutil, subprocess, tarfile, urllib.request
from datetime import datetime, timedelta, timezone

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
    """naotidej reads ./omap/<name>.nao. Gather every *.nao file from the extracted archives
    (wherever they landed) into prog_dir/omap as links."""
    omap = os.path.join(prog_dir, "omap")
    if os.path.islink(omap) or os.path.isfile(omap):
        os.remove(omap)
    elif os.path.isdir(omap):
        shutil.rmtree(omap)
    os.makedirs(omap)
    found = [p for p in glob.glob(os.path.join(WORK, "**", "*.nao"), recursive=True)
             if not os.path.abspath(p).startswith(os.path.abspath(omap) + os.sep)]
    for p in found:
        dst = os.path.join(omap, os.path.basename(p))
        if not os.path.exists(dst):
            os.symlink(os.path.abspath(p), dst)
    names = sorted(os.listdir(omap))
    log("omap files:", len(names), ", ".join(names[:40]))
    if "q1_j.nao" not in names:
        tree = []
        for root, dirs, files in os.walk(WORK):
            rel = os.path.relpath(root, WORK)
            tree.append("%s/: %s" % (rel, " ".join(sorted(files)[:15])))
        raise RuntimeError("model files not found. extracted tree:\n" + "\n".join(tree[:40]))


DRIVER = """\
      program eeftide
c     Prints MJD and tide (cm) every dtmin minutes at (x, y).
c     Input (stdin): x, y, smjd0, n, dtmin
      implicit double precision (a-h,o-z)
      logical Ldata
      read(*,*) x, y, smjd0, n, dtmin
      do 10 i = 0, n
         smjd = smjd0 + dble(i)*dtmin/1440.d0
         call naotidej(x, y, smjd, 2, 1, height, hsp, hlp, Ldata)
         if (.not. Ldata) then
            write(*,*) 'NODATA'
            stop
         endif
         write(*,'(a,f14.6,1x,f10.3)') 'T ', smjd, height
   10 continue
      end
"""

# sea points to try, nearest first (the 5-minute grid may treat the coast as land)
POINTS = [(126.85, 26.35), (126.87, 26.35), (126.85, 26.33), (126.88, 26.37), (126.90, 26.35)]
MJD_UNIX0 = 40587.0  # MJD of 1970-01-01 00:00 UTC


def build():
    fetch_and_extract()
    lib = find_driver()                    # naotidej.f = the subroutine library
    prog_dir = os.path.dirname(lib)
    link_models(prog_dir)                  # ./omap must be visible from prog_dir
    src = os.path.join(prog_dir, "eeftide.f")
    open(src, "w").write(DRIVER)
    exe = os.path.join(prog_dir, "eeftide")
    r = subprocess.run(["gfortran", "-std=legacy", "-O2", "-o", exe, src, lib],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("compile failed:\n" + (r.stdout + r.stderr)[-3000:])
    return exe, prog_dir


def run(start_utc, end_utc, dtmin=1):
    exe, prog_dir = build()
    smjd0 = MJD_UNIX0 + start_utc.timestamp() / 86400.0
    n = int((end_utc - start_utc).total_seconds() // (dtmin * 60))
    for lon, lat in POINTS:
        r = subprocess.run([exe], cwd=prog_dir, input="%f %f %f %d %f\n" % (lon, lat, smjd0, n, dtmin),
                           capture_output=True, text=True, timeout=900)
        if "NODATA" in r.stdout:
            log("no sea data at", lon, lat)
            continue
        series = []
        for line in r.stdout.splitlines():
            p = line.split()
            if len(p) == 3 and p[0] == "T":
                t = datetime.fromtimestamp((float(p[1]) - MJD_UNIX0) * 86400.0, UTC)
                series.append((t, float(p[2])))
        if r.returncode != 0 or len(series) < 600:
            raise RuntimeError("run failed (%d rows):\n%s" % (len(series), (r.stdout[:1500] + r.stderr)[-3000:]))
        log("point", lon, lat, "rows", len(series))
        return series
    raise RuntimeError("no sea grid point found near EEF Beach")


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
