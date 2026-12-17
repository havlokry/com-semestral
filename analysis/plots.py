#!/usr/bin/env python3
"""Figures for the report, one function per figure.

Reads   results/<name>/summary.csv   (made by analysis/summarize.py)
Writes  results/<name>/figures/*.png

Usage:
  python3 analysis/plots.py            # results/core2
  python3 analysis/plots.py core       # the first sweep

Needs matplotlib:  pip install matplotlib
"""
import csv
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")                     # draw to files, no window needed
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent.parent

# Same order, names and colors in every figure, so the reader learns them once.
PROTOCOLS = ["h1", "h2", "h3"]
LABELS = {"h1": "HTTP/1.1", "h2": "HTTP/2", "h3": "HTTP/3"}
COLORS = {"h1": "#257de0", "h2": "#f47230", "h3": "#00b894"}   # blue, orange, green (colorblind-safe set)
MARKERS = {"h1": "o", "h2": "s", "h3": "^"}                     # shape too, so it also works in black and white
DATASETS = ["A", "B", "C"]
DATASET_TITLES = {"A": "A: 500 small files (10 KiB)",
                  "B": "B: 5 large files (1 MiB)",
                  "C": "C: mix (2 large + 200 small)"}

plt.rcParams.update({
    "font.size": 10,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "grid.color": "#e6e6e6",
    "grid.linewidth": 0.8,
    "axes.edgecolor": "#999999",
    "axes.titlesize": 10,
    "lines.linewidth": 2,
    "lines.markersize": 6,
})


def load_summary(name):
    """summary.csv as a dict: (rtt, loss, dataset, protocol) -> row with numbers as floats."""
    cells = {}
    with open(ROOT / "results" / name / "summary.csv") as f:
        for r in csv.DictReader(f):
            row = {}
            for k, v in r.items():
                try:
                    row[k] = float(v)
                except ValueError:
                    row[k] = v           # text columns (dataset, protocol, run id) and empty values
            cells[(row["rtt_ms"], row["loss_pct"], row["dataset"], row["protocol"])] = row
    return cells


def values(cells, column, rtts, loss, dataset, protocol):
    """One column for a list of RTTs at fixed loss/dataset/protocol (NaN = gap where a cell is missing)."""
    return [cell_value(cells, (rtt, loss, dataset, protocol), column) for rtt in rtts]


def cell_value(cells, key, column):
    """One number from summary.csv; NaN if the cell or value is missing, so matplotlib leaves a gap."""
    v = cells.get(key, {}).get(column)
    return v if isinstance(v, float) else float("nan")


# --------------------------------------------------------------------------- figure 1

def fig_speed_vs_delay(cells, out_dir):
    """Download time vs RTT at 0 % loss, one panel per dataset, one line per protocol.

    Same y-axis in all panels, so the reader sees directly that delay hurts
    HTTP/1.1 on many small files (A) and barely matters for large files (B)."""
    rtts = [0, 25, 50, 100, 200]
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.6), sharey=True)
    for ax, ds in zip(axes, DATASETS):
        for p in PROTOCOLS:
            med = values(cells, "total_s_median", rtts, 0, ds, p)
            lo = values(cells, "total_s_min", rtts, 0, ds, p)
            hi = values(cells, "total_s_max", rtts, 0, ds, p)
            ax.plot(rtts, med, color=COLORS[p], marker=MARKERS[p], label=LABELS[p])
            ax.fill_between(rtts, lo, hi, color=COLORS[p], alpha=0.15, linewidth=0)   # min-max of the reps
        ax.set_title(DATASET_TITLES[ds])
        ax.set_xlabel("round-trip time [ms]")
        ax.set_xticks(rtts)
        ax.set_ylim(bottom=0)
    axes[0].set_ylabel("download time [s]")
    axes[0].legend(frameon=False, loc="upper left")
    fig.suptitle("Download time vs delay (0 % loss, 20 Mbit/s, median of 5 runs, band = min–max)", fontsize=11)
    fig.tight_layout()
    path = out_dir / "fig1_speed_vs_delay.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# --------------------------------------------------------------------------- figure 2

def fig_speed_vs_loss(cells, out_dir):
    """Download time vs packet loss: top row at 100 ms RTT, bottom row at 25 ms.

    Loss levels are drawn evenly spaced (0, 0.5, 1, 2, 5 %) so the low-loss points
    aren't squashed together. Log y-axis, because times range from ~2 s to ~90 s.
    The band is min-max of the reps: these cells are noisy, the band shows how much."""
    losses = [0, 0.5, 1, 2, 5]
    x = list(range(len(losses)))                       # even spacing, labelled with the loss values
    rows = [100, 25]
    fig, axes = plt.subplots(len(rows), 3, figsize=(11, 6.4), sharex=True, sharey=True)
    for i, rtt in enumerate(rows):
        for ax, ds in zip(axes[i], DATASETS):
            for p in PROTOCOLS:
                med = [cell_value(cells, (rtt, l, ds, p), "total_s_median") for l in losses]
                lo = [cell_value(cells, (rtt, l, ds, p), "total_s_min") for l in losses]
                hi = [cell_value(cells, (rtt, l, ds, p), "total_s_max") for l in losses]
                ax.plot(x, med, color=COLORS[p], marker=MARKERS[p], label=LABELS[p])
                ax.fill_between(x, lo, hi, color=COLORS[p], alpha=0.15, linewidth=0)
            ax.set_yscale("log")
            ax.set_xticks(x, [f"{l:g}" for l in losses])
            if i == 0:
                ax.set_title(DATASET_TITLES[ds])
            if i == len(rows) - 1:
                ax.set_xlabel("packet loss per direction [%]")
        axes[i][0].set_ylabel(f"download time [s]\nRTT {rtt} ms")
    for ax in axes.flat:                               # plain numbers on the log axis (2, 5, 10, 20 ...)
        ax.set_yticks([2, 5, 10, 20, 50, 100], ["2", "5", "10", "20", "50", "100"])
        ax.minorticks_off()
    axes[0][0].legend(frameon=False, loc="upper left")
    fig.suptitle("Download time vs packet loss (20 Mbit/s, median of 5–10 runs, band = min–max, log scale)",
                 fontsize=11)
    fig.tight_layout()
    path = out_dir / "fig2_speed_vs_loss.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# --------------------------------------------------------------------------- figure 3

TIE = 1.10          # fastest must be at least 10 % faster than the runner-up to count as a win


def tint(hex_color, amount):
    """Mix a color with white (amount 0 = white, 1 = full color), so the text on top stays readable."""
    rgb = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return [1 - amount * (1 - c) for c in rgb]


def fig_winner(cells, out_dir):
    """Who is fastest in every RTT x loss cell, one heatmap per dataset.

    Cell color = winning protocol, text = winner and its speedup over the runner-up
    (median total_s). Cells where the gap is under 10 % are grey "tie", because the
    rep-to-rep noise is about that large; those aren't real wins."""
    rtts = [0, 25, 50, 100, 200]
    losses = [0, 0.5, 1, 2, 5]
    tie_color = [0.92, 0.92, 0.92]
    fig, axes = plt.subplots(1, 3, figsize=(12, 4.2))
    for ax, ds in zip(axes, DATASETS):
        image = []
        for loss in losses:
            line = []
            for rtt in rtts:
                times = {p: cell_value(cells, (rtt, loss, ds, p), "total_s_median") for p in PROTOCOLS}
                ranked = sorted(times, key=times.get)            # fastest first
                best, second = ranked[0], ranked[1]
                speedup = times[second] / times[best]
                if speedup < TIE:
                    line.append(tie_color)
                    text, weight = f"tie\n{speedup:.2f}×", "normal"
                else:
                    # stronger color for a bigger win (capped at 2x)
                    line.append(tint(COLORS[best], 0.35 + 0.45 * min(1, (speedup - 1) / 1.0)))
                    text, weight = f"{LABELS[best]}\n{speedup:.1f}×", "bold"
                ax.text(rtts.index(rtt), losses.index(loss), text, ha="center", va="center",
                        fontsize=8, color="#191919", fontweight=weight)
            image.append(line)
        ax.imshow(image, origin="lower", aspect="auto")
        ax.set_xticks(range(len(rtts)), [f"{r:g}" for r in rtts])
        ax.set_yticks(range(len(losses)), [f"{l:g}" for l in losses])
        ax.set_xlabel("round-trip time [ms]")
        ax.set_title(DATASET_TITLES[ds])
        ax.grid(False)
        for side in ax.spines.values():
            side.set_visible(False)
        ax.set_xticks([x - 0.5 for x in range(1, len(rtts))], minor=True)   # white lines between cells
        ax.set_yticks([y - 0.5 for y in range(1, len(losses))], minor=True)
        ax.grid(which="minor", color="white", linewidth=2)
        ax.tick_params(which="both", length=0)
    axes[0].set_ylabel("packet loss per direction [%]")
    handles = [plt.Rectangle((0, 0), 1, 1, color=tint(COLORS[p], 0.6)) for p in PROTOCOLS]
    handles.append(plt.Rectangle((0, 0), 1, 1, color=tie_color))
    fig.legend(handles, [LABELS[p] for p in PROTOCOLS] + ["tie (< 10 % apart)"],
               loc="lower center", ncol=4, frameon=False)
    fig.suptitle("Fastest protocol per network condition (text = speedup over the runner-up, median download time)",
                 fontsize=11)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    path = out_dir / "fig3_winner.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# --------------------------------------------------------------------------- figure 4

def fig_overhead(cells, out_dir, rtt=100):
    """Bytes on the wire beyond the file contents, grouped by loss, at a fixed RTT.

    Counts bytes SENT, including packets netem dropped (sent_* columns), so the
    cost of retransmissions shows up. Each bar is stacked: the solid part is
    server->client extra (headers, framing, retransmissions), the light part on top
    is client->server traffic (requests, ACKs). Together they are sent_overhead_pct.
    The thin black line is the min-max of the total over the reps."""
    losses = [0, 0.5, 1, 2, 5]
    width = 0.26
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.8), sharey=True)
    for ax, ds in zip(axes, DATASETS):
        for j, p in enumerate(PROTOCOLS):
            xs = [i + (j - 1) * width for i in range(len(losses))]      # 3 bars side by side per loss level
            s2c = [cell_value(cells, (rtt, l, ds, p), "sent_s2c_pct_median") for l in losses]
            c2s = [cell_value(cells, (rtt, l, ds, p), "sent_c2s_pct_median") for l in losses]
            lo = [cell_value(cells, (rtt, l, ds, p), "sent_overhead_pct_min") for l in losses]
            hi = [cell_value(cells, (rtt, l, ds, p), "sent_overhead_pct_max") for l in losses]
            ax.bar(xs, s2c, width * 0.92, color=COLORS[p], label=LABELS[p])
            ax.bar(xs, c2s, width * 0.92, bottom=s2c, color=tint(COLORS[p], 0.4))
            ax.vlines(xs, lo, hi, color="#191919", linewidth=0.8)
        ax.set_xticks(range(len(losses)), [f"{l:g}" for l in losses])
        ax.set_xlabel("packet loss per direction [%]")
        ax.set_title(DATASET_TITLES[ds])
        ax.grid(axis="x", visible=False)
    axes[0].set_ylabel("overhead [% of payload]")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="lower center", ncol=3, frameon=False)
    fig.suptitle(f"Bytes sent beyond the payload, incl. lost packets (RTT {rtt} ms; solid = server→client, "
                 "light = client→server; median, line = min–max)", fontsize=11)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    path = out_dir / "fig4_overhead.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# --------------------------------------------------------------------------- figure 5

def fig_cpu(cells, out_dir, rtt=100):
    """CPU time per run, grouped by loss, at a fixed RTT. Top row server (nginx),
    bottom row client (curl). Each bar: solid = user time (the program itself; QUIC
    runs here), light = system time (the kernel; TCP runs here).
    Each row has its own y-scale (the client's curl+quiche uses ~10x more CPU than nginx),
    the panels within a row share it."""
    losses = [0, 0.5, 1, 2, 5]
    width = 0.26
    fig, axes = plt.subplots(2, 3, figsize=(11, 6.4), sharex=True, sharey="row")
    for row, who in enumerate(["server", "client"]):
        for ax, ds in zip(axes[row], DATASETS):
            for j, p in enumerate(PROTOCOLS):
                xs = [i + (j - 1) * width for i in range(len(losses))]
                user = [cell_value(cells, (rtt, l, ds, p), f"{who}_user_ms_median") for l in losses]
                sys_ = [cell_value(cells, (rtt, l, ds, p), f"{who}_sys_ms_median") for l in losses]
                ax.bar(xs, user, width * 0.92, color=COLORS[p], label=LABELS[p])
                ax.bar(xs, sys_, width * 0.92, bottom=user, color=tint(COLORS[p], 0.4))
            ax.set_xticks(range(len(losses)), [f"{l:g}" for l in losses])
            ax.grid(axis="x", visible=False)
            if row == 0:
                ax.set_title(DATASET_TITLES[ds])
            else:
                ax.set_xlabel("packet loss per direction [%]")
        axes[row][0].set_ylabel(f"{who} CPU time [ms]\n({'nginx' if who == 'server' else 'curl'})")
    fig.legend(*axes[0][0].get_legend_handles_labels(), loc="lower center", ncol=3, frameon=False)
    fig.suptitle(f"CPU time per download (RTT {rtt} ms; solid = user space, light = kernel; median)",
                 fontsize=11)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    path = out_dir / "fig5_cpu.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# --------------------------------------------------------------------------- figure 6

def fig_handshake(cells, out_dir):
    """Connection setup vs RTT at 0 % loss, with the theoretical lines 1x, 2x, 3x RTT.

    tls_s = handshake done (TCP + TLS 1.3 for HTTP/1.1, QUIC for HTTP/3),
    first_byte_s = first response byte (handshake + one request round trip).
    The handshake doesn't depend on the dataset, so each point is the median of the
    three datasets' medians. HTTP/2 is left out: it uses exactly the same TCP+TLS
    handshake as HTTP/1.1."""
    rtts = [0, 25, 50, 100, 200]

    def pooled(column, p):
        out = []
        for rtt in rtts:
            vals = sorted(cell_value(cells, (rtt, 0, ds, p), column + "_median") for ds in DATASETS)
            out.append(vals[1] * 1000)                    # middle of the three, in ms
        return out

    fig, ax = plt.subplots(figsize=(6.5, 4.4))
    for k, style in ((1, ":"), (2, "--"), (3, "-.")):
        ax.plot(rtts, [k * r for r in rtts], color="#999999", linewidth=1, linestyle=style)
        ax.text(rtts[-1] + 4, k * rtts[-1], f"{k}×RTT", va="center", fontsize=8, color="#666666")
    lines = [("h1", "tls_s", "HTTP/1.1 handshake (TCP+TLS)", "-"),
             ("h1", "first_byte_s", "HTTP/1.1 first byte", (0, (4, 2))),
             ("h3", "tls_s", "HTTP/3 handshake (QUIC)", "-"),
             ("h3", "first_byte_s", "HTTP/3 first byte", (0, (4, 2)))]
    for p, col, label, style in lines:
        ax.plot(rtts, pooled(col, p), color=COLORS[p], marker=MARKERS[p], linestyle=style, label=label)
    ax.set_xticks(rtts)
    ax.set_xlim(-5, rtts[-1] + 30)
    ax.set_ylim(bottom=0)
    ax.set_xlabel("round-trip time [ms]")
    ax.set_ylabel("time since start [ms]")
    ax.legend(frameon=False, loc="upper left", fontsize=8)
    ax.set_title("Connection setup and first byte vs delay (0 % loss, median)", fontsize=10)
    fig.tight_layout()
    path = out_dir / "fig6_handshake.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# --------------------------------------------------------------------------- figures 7 and 8 (per file)

def load_files(name, run_ids):
    """files.csv rows for some runs: run_id -> list of (start_s, done_s), sorted by start."""
    wanted = set(run_ids)
    runs = {r: [] for r in wanted}
    with open(ROOT / "results" / name / "files.csv") as f:
        for r in csv.DictReader(f):
            if r["run_id"] in wanted:
                runs[r["run_id"]].append((float(r["start_s"]), float(r["done_s"])))
    return {k: sorted(v) for k, v in runs.items()}


def fig_files_done(cells, out_dir, name, dataset="A", rtt=100, losses=(0, 1)):
    """Cumulative number of finished files over time, for the typical (median) run of
    each protocol. Flat parts are waiting, steep parts are many files finishing together."""
    fig, axes = plt.subplots(1, len(losses), figsize=(11, 3.8), sharey=True)
    for ax, loss in zip(axes, losses):
        ids = {p: cells.get((rtt, loss, dataset, p), {}).get("median_run_id") for p in PROTOCOLS}
        files = load_files(name, [i for i in ids.values() if i])
        for p in PROTOCOLS:
            if not ids[p] or not files.get(ids[p]):
                continue
            done = sorted(d for _, d in files[ids[p]])
            ax.step([0] + done, range(len(done) + 1), where="post", color=COLORS[p], label=LABELS[p])
        ax.set_xlabel("time since the first request [s]")
        ax.set_title(f"{DATASET_TITLES[dataset]}, RTT {rtt} ms, {loss:g} % loss")
        ax.set_xlim(left=0)
        ax.set_ylim(bottom=0)
    axes[0].set_ylabel("files finished")
    axes[0].legend(frameon=False, loc="lower right")
    fig.suptitle("Files finished over time (one typical run per protocol: the rep closest to the median)",
                 fontsize=11)
    fig.tight_layout()
    path = out_dir / "fig7_files_done.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


def fig_waterfall(cells, out_dir, name, dataset="A", rtt=100, losses=(0, 1), first=500):
    """Waterfall of one typical run per protocol: one bar per file from its start to its
    end, sorted by start time. One row per loss level, one column per protocol.
    HTTP/1.1 starts files in a staircase (6 at a time, one per connection);
    HTTP/2 and HTTP/3 request up to 100 at once (curl --parallel-max 100).
    Panels in a row share the time axis (the 1 % runs take much longer than the 0 % ones)."""
    fig, axes = plt.subplots(len(losses), 3, figsize=(11, 4.2 * len(losses) + 0.6),
                             sharex="row", sharey=True, squeeze=False)
    for row, loss in enumerate(losses):
        for ax, p in zip(axes[row], PROTOCOLS):
            run_id = cells.get((rtt, loss, dataset, p), {}).get("median_run_id")
            rows = load_files(name, [run_id]).get(run_id, [])[:first] if run_id else []
            for y, (start, done) in enumerate(rows):
                ax.barh(y, done - start, left=start, height=1.0, color=COLORS[p], linewidth=0)
            if row == 0:
                ax.set_title(LABELS[p])
            if row == len(losses) - 1:
                ax.set_xlabel("time since the first request [s]")
            ax.grid(axis="y", visible=False)
        axes[row][0].set_xlim(left=0)       # after drawing the whole row, so no run gets cut off
        axes[row][0].set_ylabel(f"{loss:g} % loss\nfile (in start order)")
    axes[0][0].invert_yaxis()                                # first file on top, like a browser waterfall
    fig.suptitle(f"Request waterfall: {DATASET_TITLES[dataset]}, RTT {rtt} ms (typical run per protocol)",
                 fontsize=11)
    fig.tight_layout()
    path = out_dir / "fig8_waterfall.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# --------------------------------------------------------------------------- figure 9

# Illustrative network profiles (round-trip time ms, loss % per direction). These are
# typical orders of magnitude, not measurements of real networks.
PROFILES = [("fixed line", 25, 0), ("Wi-Fi", 50, 0.5), ("mobile", 100, 1), ("bad mobile", 200, 2)]


def fig_profiles(cells, out_dir):
    """Download time in a few illustrative network profiles: one panel per dataset,
    groups of 3 bars (HTTP/1.1, 2, 3) per profile. Median, line = min-max.
    Each panel has its own y-scale, since A/C and B differ a lot."""
    width = 0.26
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.9))
    for ax, ds in zip(axes, DATASETS):
        for j, p in enumerate(PROTOCOLS):
            xs = [i + (j - 1) * width for i in range(len(PROFILES))]
            med = [cell_value(cells, (rtt, loss, ds, p), "total_s_median") for _, rtt, loss in PROFILES]
            lo = [cell_value(cells, (rtt, loss, ds, p), "total_s_min") for _, rtt, loss in PROFILES]
            hi = [cell_value(cells, (rtt, loss, ds, p), "total_s_max") for _, rtt, loss in PROFILES]
            ax.bar(xs, med, width * 0.92, color=COLORS[p], label=LABELS[p])
            ax.vlines(xs, lo, hi, color="#191919", linewidth=0.8)
        ax.set_xticks(range(len(PROFILES)),
                      [f"{name}\n{rtt} ms, {loss:g} %" for name, rtt, loss in PROFILES], fontsize=8)
        ax.set_title(DATASET_TITLES[ds])
        ax.set_ylim(bottom=0)
        ax.grid(axis="x", visible=False)
    axes[0].set_ylabel("download time [s]")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="lower center", ncol=3, frameon=False)
    fig.suptitle("Download time in illustrative network profiles (median, line = min–max)", fontsize=11)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    path = out_dir / "fig9_profiles.png"
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


# --------------------------------------------------------------------------- main

FIGURES = [fig_speed_vs_delay, fig_speed_vs_loss, fig_winner, fig_overhead, fig_cpu, fig_handshake,
           fig_profiles]
FILE_FIGURES = [fig_files_done, fig_waterfall]      # these also read files.csv


def main():
    # python3 analysis/plots.py [results name] [only figures whose name contains these words]
    # e.g.  python3 analysis/plots.py wf waterfall files_done
    name = sys.argv[1] if len(sys.argv) > 1 else "core2"
    only = sys.argv[2:]
    cells = load_summary(name)
    out_dir = ROOT / "results" / name / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)
    for fig in FIGURES + FILE_FIGURES:
        if only and not any(w in fig.__name__ for w in only):
            continue
        args = (cells, out_dir, name) if fig in FILE_FIGURES else (cells, out_dir)
        print("wrote", fig(*args).relative_to(ROOT))


if __name__ == "__main__":
    main()
