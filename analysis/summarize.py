#!/usr/bin/env python3
"""Summarise a sweep into one CSV for the graphs.

Reads   results/<name>/results.csv   (one row per run, written by bench/run.py)
Writes  results/<name>/summary.csv   (one row per rtt x loss x dataset x protocol)

For every metric it writes <metric>_median, _mean, _min and _max over the
successful reps of that cell. total_s also gets _cv (std / mean), which says
how noisy the cell is. Failed runs (ok=0) are left out and counted in n_failed.

Usage:
  python3 analysis/summarize.py              # results/core2
  python3 analysis/summarize.py core         # results/core (the first sweep)

Only the standard library is used, so it runs without pandas.
"""
import csv
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def num(row, key):
    v = row.get(key, "")
    return float(v) if v not in ("", None) else None


def sent_bytes(row, side):
    """Bytes one side sent = bytes that left the interface + the packets netem dropped,
    each counted at that side's average packet size."""
    tx, pkts, drops = num(row, f"{side}_tx_bytes"), num(row, f"{side}_tx_pkts"), num(row, f"{side}_netem_drops")
    return tx * (1 + drops / pkts)


# Metrics computed per run. Each entry: output name -> function(run row) -> number or None.
METRICS = {
    # --- speed (seconds)
    "total_s":        lambda r: num(r, "total_s"),       # whole dataset downloaded
    "t50_s":          lambda r: num(r, "t50_s"),         # half of the files done
    "t90_s":          lambda r: num(r, "t90_s"),         # 90 % of the files done
    "goodput_mbit":   lambda r: num(r, "payload_bytes") * 8 / num(r, "total_s") / 1e6,

    # --- connection setup (seconds, from the first file that opened a connection)
    "connect_s":      lambda r: num(r, "connect_s"),     # TCP connect (h3: QUIC ready)
    "tls_s":          lambda r: num(r, "tls_s"),         # handshake done (TCP+TLS or QUIC)
    "first_byte_s":   lambda r: num(r, "first_byte_s"),  # first response byte
    "connections":    lambda r: num(r, "connections"),

    # --- overhead: bytes that crossed the link compared with the file contents (%)
    "overhead_pct":   lambda r: ((num(r, "s_tx_bytes") + num(r, "c_tx_bytes")) / num(r, "payload_bytes") - 1) * 100,
    # split of the same total: server->client (data + headers + retransmissions) ...
    "overhead_s2c_pct": lambda r: (num(r, "s_tx_bytes") / num(r, "payload_bytes") - 1) * 100,
    # ... and client->server (requests + ACKs), as % of the payload
    "overhead_c2s_pct": lambda r: num(r, "c_tx_bytes") / num(r, "payload_bytes") * 100,
    # Same, but counting what each side SENT: tx counters only see packets that got past
    # netem, so add the dropped ones back (scaled by the average packet size).
    "sent_overhead_pct": lambda r: ((sent_bytes(r, "s") + sent_bytes(r, "c")) / num(r, "payload_bytes") - 1) * 100,
    "sent_s2c_pct":   lambda r: (sent_bytes(r, "s") / num(r, "payload_bytes") - 1) * 100,
    "sent_c2s_pct":   lambda r: sent_bytes(r, "c") / num(r, "payload_bytes") * 100,
    "s_tx_bytes":     lambda r: num(r, "s_tx_bytes"),
    "c_tx_bytes":     lambda r: num(r, "c_tx_bytes"),
    "s_tx_pkts":      lambda r: num(r, "s_tx_pkts"),
    "c_tx_pkts":      lambda r: num(r, "c_tx_pkts"),

    # --- CPU (milliseconds during the run)
    "server_cpu_ms":  lambda r: num(r, "server_cpu_ms"),
    "server_user_ms": lambda r: num(r, "server_user_ms"),  # nginx itself (QUIC runs here)
    "server_sys_ms":  lambda r: num(r, "server_sys_ms"),   # kernel (TCP runs here)
    "client_cpu_ms":  lambda r: num(r, "client_cpu_ms"),
    "client_user_ms": lambda r: num(r, "client_user_ms"),
    "client_sys_ms":  lambda r: num(r, "client_sys_ms"),

    # --- loss actually seen (%)
    "s_drop_pct":     lambda r: num(r, "s_netem_drops") / max(1, num(r, "s_tx_pkts") + num(r, "s_netem_drops")) * 100,
    "c_drop_pct":     lambda r: num(r, "c_netem_drops") / max(1, num(r, "c_tx_pkts") + num(r, "c_netem_drops")) * 100,
    "s_tcp_retrans_pct": lambda r: (num(r, "s_tcp_retrans") / num(r, "s_tcp_out_segs") * 100
                                    if num(r, "s_tcp_out_segs") else None),
}

KEYS = ["rtt_ms", "loss_pct", "dataset", "protocol"]


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "core2"
    src = ROOT / "results" / name / "results.csv"
    dst = ROOT / "results" / name / "summary.csv"
    with open(src) as f:
        runs = list(csv.DictReader(f))

    cells = {}
    for r in runs:
        key = (float(r["rtt_ms"]), float(r["loss_pct"]), r["dataset"], r["protocol"])
        cells.setdefault(key, []).append(r)

    header = KEYS + ["n", "n_failed", "median_run_id"]
    for m in METRICS:
        header += [f"{m}_median", f"{m}_mean", f"{m}_min", f"{m}_max"]
        if m == "total_s":
            header.append("total_s_cv")

    out_rows = []
    for (rtt, loss, ds, proto), rs in sorted(cells.items()):
        ok = [r for r in rs if r["ok"] == "1"]
        row = {"rtt_ms": f"{rtt:g}", "loss_pct": f"{loss:g}", "dataset": ds, "protocol": proto,
               "n": len(ok), "n_failed": len(rs) - len(ok)}
        if ok:
            # The rep whose total_s is closest to the median: use its run_id to pick
            # the "typical" run from files.csv for the step plot and the waterfall.
            med = statistics.median(num(r, "total_s") for r in ok)
            row["median_run_id"] = min(ok, key=lambda r: abs(num(r, "total_s") - med))["run_id"]
        for m, fn in METRICS.items():
            vals = []
            for r in ok:
                try:
                    v = fn(r)
                except (TypeError, ZeroDivisionError):
                    v = None
                if v is not None:
                    vals.append(v)
            if vals:
                mean = statistics.fmean(vals)
                row.update({f"{m}_median": round(statistics.median(vals), 4), f"{m}_mean": round(mean, 4),
                            f"{m}_min": round(min(vals), 4), f"{m}_max": round(max(vals), 4)})
                if m == "total_s":
                    sd = statistics.stdev(vals) if len(vals) > 1 else 0.0
                    row["total_s_cv"] = round(sd / mean, 4) if mean else ""
        out_rows.append(row)

    with open(dst, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header, restval="")
        w.writeheader()
        w.writerows(out_rows)

    failed = sum(r["n_failed"] for r in out_rows)
    print(f"{len(runs)} runs ({failed} failed, left out) -> {len(out_rows)} cells -> {dst.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
