"""README charts from committed raw data only, written as deterministic PNGs.

Usage: python scripts/make_charts.py [--check]
  default  write docs/img/*.png
  --check  write nothing; exit 1 if any PNG would change (CI regeneration diff)

Runs are read with experiments/analysis.py, so validity, counted runs and the A8 own-pod
filter are the same as in the SUMMARY.md files. Determinism: Agg backend, the DejaVu Sans
font bundled with matplotlib, fixed size and dpi. The rendered pixels are identical on macOS
arm64 and Linux amd64, but Pillow's PNG bytes are not (its arm64 wheel bundles zlib-ng), so the
PNG is written here: RGB, no metadata chunks, filter 0, stdlib zlib level 9 (stock zlib 1.2.12,
1.3 and 1.3.1 give the same bytes for these charts; zlib-ng does not and is refused).
Colours: categorical slots 1 (blue) and 2 (orange); every series is also direct-labelled
or distinguished by marker shape, so identity never rests on colour alone.
"""

from __future__ import annotations

import io
import struct
import sys
import zlib
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from PIL import Image  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from experiments import analysis as A  # noqa: E402

RESULTS = REPO / "experiments" / "results"
OUT = REPO / "docs" / "img"
BLUE, ORANGE = "#257de0", "#f47230"
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"
DPI = 110

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 10,
    "axes.edgecolor": TEXT2,
    "axes.labelcolor": TEXT,
    "axes.titlesize": 11,
    "axes.titleweight": "bold",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "grid.color": GRID,
    "grid.linewidth": 0.8,
    "xtick.color": TEXT2,
    "ytick.color": TEXT2,
    "lines.linewidth": 2,
    "svg.hashsalt": "shedguard",
})


def counted(exp: str, cond: str) -> list[A.Run]:
    runs = A.load_runs(RESULTS / exp / "raw")
    return A.counted(runs, cond, A.EXPERIMENTS[exp]["runs"])


def encode_png(rgb: bytes, width: int, height: int) -> bytes:
    """Minimal PNG: IHDR (8-bit RGB), one IDAT, IEND. Filter 0 on every row."""
    if "ng" in zlib.ZLIB_RUNTIME_VERSION.lower():
        raise SystemExit(f"zlib {zlib.ZLIB_RUNTIME_VERSION}: zlib-ng output differs from stock zlib")

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    row = width * 3
    raw = b"".join(b"\x00" + rgb[y * row:(y + 1) * row] for y in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI)
    plt.close(fig)
    im = Image.open(io.BytesIO(buf.getvalue())).convert("RGBA")
    if im.getchannel("A").getextrema() != (255, 255):
        raise SystemExit("chart has transparent pixels; the RGB encoder would drop them")
    return encode_png(im.convert("RGB").tobytes(), *im.size)


def ref_line(ax, y: float, label: str, *, va: str = "bottom") -> None:
    ax.axhline(y, color=TEXT2, linewidth=1, linestyle=(0, (4, 3)), zorder=1)
    ax.annotate(label, xy=(1, y), xycoords=("axes fraction", "data"), xytext=(-2, 2 if va == "bottom" else -2),
                textcoords="offset points", ha="right", va=va, fontsize=8.5, color=TEXT2)


# (a) E1: /checkout success per run, OFF vs ON
def chart_checkout_success() -> bytes:
    fig, ax = plt.subplots(figsize=(7, 3.8))
    for x, cond, color, marker in ((0, "off", ORANGE, "s"), (1, "on", BLUE, "o")):
        rs = counted("e1", cond)
        ys = [float(r.m["checkout_success"]) * 100 for r in rs]
        xs = [x + (i - 2) * 0.06 for i in range(len(ys))]
        ax.scatter(xs, ys, s=64, color=color, marker=marker, edgecolors="white", linewidths=2, zorder=3)
        lo, hi = min(ys), max(ys)
        ax.annotate(f"{lo:.2f}–{hi:.2f}%", xy=(x + 0.2, (lo + hi) / 2), va="center", fontsize=9, color=TEXT)
    ref_line(ax, 99.0, "E1 pass line: ON median ≥ 99.0%")
    ax.set_xticks([0, 1], ["shedding OFF (5 runs)", "shedding ON (5 runs)"])
    ax.set_xlim(-0.5, 1.75)
    ax.set_ylim(-3, 105)
    ax.set_ylabel("/checkout success, measure window (%)")
    ax.set_title("E1 at 6×: /checkout success per run")
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    return png(fig)


# (b) E1 ON: shed fraction by priority
PRIORITY_ROUTES = (("BULK", "analytics"), ("BEST_EFFORT", "recommendations"),
                   ("DEGRADED", "search"), ("CRITICAL", "checkout"))


def chart_shed_by_priority() -> bytes:
    rs = counted("e1", "on")
    fig, ax = plt.subplots(figsize=(7, 3.8))
    for x, (label, route) in enumerate(PRIORITY_ROUTES):
        pri = A.ROUTE_PRIORITY[route]
        fr = [r.m["shed_by_priority"][pri] / r.m["route_requests"][route] * 100 for r in rs]
        med = float(A.median(fr))
        ax.bar(x, med, width=0.55, color=BLUE, zorder=2)
        ax.scatter([x + (i - 2) * 0.07 for i in range(len(fr))], fr, s=22, color=TEXT,
                   zorder=3, edgecolors="white", linewidths=1)
        ax.annotate(f"{med:.2f}%", xy=(x, max(fr)), xytext=(0, 5), textcoords="offset points",
                    ha="center", fontsize=9, color=TEXT)
    ax.set_xticks(range(4), [f"{p}\n/{r}" for p, r in PRIORITY_ROUTES])
    ax.set_ylim(0, 108)
    ax.set_ylabel("requests shed, measure window (%)")
    ax.set_title("E1 ON at 6×: share of each priority shed (bar = median, dots = runs)")
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    return png(fig)


# (c) E4: Ready replicas over time, ON vs ON-LOW
def ready_steps(run: A.Run, exp: str) -> tuple[list[float], list[int]]:
    d = RESULTS / exp / "raw" / run.path
    meta = A.load_json(d / "run.json")
    t0, off = float(meta["t0_vm"]), float(meta["clock_offset_vm_minus_host_s"])
    end = A.WARMUP_S + int(meta["measure_s"]) + A.COOLDOWN_S
    tl = A.ready_timeline(A.load_jsonl(d / "pods-watch.jsonl"), off)
    xs, ys = [0.0], [A.ready_at(tl, t0)]
    for ts, n in tl:
        if 0 < ts - t0 <= end:
            xs.append(ts - t0)
            ys.append(n)
    xs.append(float(end))
    ys.append(ys[-1])
    return xs, ys


def chart_e4_replicas() -> bytes:
    fig, axes = plt.subplots(2, 1, figsize=(7, 4.6), sharex=True, sharey=True)
    for ax, cond, color, name in ((axes[0], "on", BLUE, "ON (bands from u 0.70)"),
                                  (axes[1], "on-low", ORANGE, "ON-LOW (bands from u 0.50)")):
        for r in counted("e4", cond):
            xs, ys = ready_steps(r, "e4")
            ax.step(xs, ys, where="post", color=color, alpha=0.75, linewidth=1.6)
        ax.axvspan(A.WARMUP_S, A.WARMUP_S + 300, color=GRID, alpha=0.5, zorder=0, linewidth=0)
        ax.set_title(f"{name}: 5 runs overlaid", loc="left", fontsize=10)
        ax.set_yticks([1, 2, 3])
        ax.set_ylim(0.6, 3.4)
        ax.set_ylabel("Ready replicas")
        ax.grid(axis="x", visible=False)
    axes[1].set_xlabel("seconds since run start (measure phase starts at 60 s)")
    fig.suptitle("E4 at 6×: Ready replicas over time", fontweight="bold", fontsize=11)
    fig.tight_layout()
    return png(fig)


# (d) E5-info at 1×: the shedder's 1 s gauge vs the HPA's utilisation
def e5info_series(run: A.Run) -> tuple[list, list, list, list]:
    d = RESULTS / "e5info" / "raw" / run.path
    meta = A.load_json(d / "run.json")
    t0, off = float(meta["t0_vm"]), float(meta["clock_offset_vm_minus_host_s"])
    end = A.WARMUP_S + int(meta["measure_s"])
    pods = A.run_pods(A.load_jsonl(d / "pods-watch.jsonl"))
    gauge, _ = A.restrict_to_pods(A.load_json(d / "prom" / "cpu_utilization.json"), pods)
    g = sorted((float(t) - t0, float(v) * 100) for s in A.prom_series(gauge) for t, v in s["values"]
               if 0 <= float(t) - t0 <= end)
    h = [(x["t_host"] + off - t0, x["cpu_util_pct"]) for x in A.load_jsonl(d / "hpa.jsonl")
         if x["cpu_util_pct"] is not None and 0 <= x["t_host"] + off - t0 <= end]
    return [t for t, _ in g], [v for _, v in g], [t for t, _ in h], [v for _, v in h]


def chart_e5info_signals() -> bytes:
    rs = counted("e5info", "on")
    fig, axes = plt.subplots(len(rs), 1, figsize=(7.6, 7.4), sharex=True, sharey=True)
    for ax, r in zip(axes, rs):
        gx, gy, hx, hy = e5info_series(r)
        ax.plot(gx, gy, color=BLUE, linewidth=1.4, label="shedder: app's 1 s CPU gauge (scraped every 5 s)")
        ax.step(hx, hy, where="post", color=ORANGE, linewidth=1.8,
                label="HPA: reported CPU utilisation")
        for y, txt, va in ((77, "77 scale-out", "bottom"), (70, "70 target", "top")):
            ax.axhline(y, color=TEXT2, linewidth=1, linestyle=(0, (4, 3)), zorder=1)
            ax.annotate(txt, xy=(1, y), xycoords=("axes fraction", "data"), xytext=(4, 0),
                        textcoords="offset points", ha="left", va=va, fontsize=7.5, color=TEXT2,
                        annotation_clip=False)
        ax.axvspan(A.WARMUP_S, A.WARMUP_S + 300, color=GRID, alpha=0.5, zorder=0, linewidth=0)
        ax.set_ylim(0, 105)
        ax.set_yticks([0, 50, 100])
        ax.set_ylabel(r.path.replace("-on", ""), fontsize=8.5)
        ax.grid(axis="x", visible=False)
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 0.955), ncols=2,
               fontsize=8, frameon=False)
    axes[-1].set_xlabel("seconds since run start (measure phase starts at 60 s)")
    fig.supylabel("% of the pod's CPU request", fontsize=9, color=TEXT)
    fig.suptitle("E5-info at 1×: shedder signal vs HPA signal, ON, 5 runs", fontweight="bold", fontsize=11)
    fig.tight_layout(rect=(0, 0, 0.93, 0.95))
    return png(fig)


CHARTS = {
    "e1-checkout-success.png": chart_checkout_success,
    "e1-shed-by-priority.png": chart_shed_by_priority,
    "e4-ready-replicas.png": chart_e4_replicas,
    "e5info-signals.png": chart_e5info_signals,
}


def main(argv: list[str]) -> int:
    check = "--check" in argv
    changed = []
    OUT.mkdir(parents=True, exist_ok=True)
    for name, make in CHARTS.items():
        data, path = make(), OUT / name
        if check:
            if not path.is_file() or path.read_bytes() != data:
                changed.append(str(path.relative_to(REPO)))
        else:
            path.write_bytes(data)
            print(f"wrote {path.relative_to(REPO)}")
    if changed:
        print("would change: " + ", ".join(changed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
