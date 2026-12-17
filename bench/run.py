#!/usr/bin/env python3
"""Benchmark runner: HTTP/1.1 vs HTTP/2 vs HTTP/3 under emulated network conditions.

Runs on the Ubuntu host and drives the containers from docker-compose.yml with
`docker exec`. For every run it:

  1. reads CPU counters (cgroup) of the nginx and curl containers and the
     interface + netem counters of both network namespaces,
  2. optionally starts tcpdump,
  3. downloads one whole dataset with curl, forcing one HTTP version,
     stamping each finished file with the time it arrived,
  4. reads all counters again,
  5. appends one row to results.csv and one row per file to files.csv.

Results are appended as they are produced, and finished runs are skipped when
the same command is started again, so an interrupted sweep can simply be resumed.

Examples:
  python3 bench/run.py --preset pilot            # 48 quick runs at the extreme settings, sanity check + timing
  python3 bench/run.py --preset core             # the overnight sweep
  python3 bench/run.py --preset core --capture first
  python3 bench/run.py --out ext_jitter --rtts 50 100 --losses 0 1 --jitter 10
"""
import argparse
import csv
import json
import math
import os
import platform
import random
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SERVER, CLIENT = "hv-server", "hv-client"
SERVER_NET, CLIENT_NET = "hv-server-net", "hv-client-net"

# curl options per protocol. HTTP/1.1 gets up to 6 parallel connections like a
# browser; HTTP/2 and HTTP/3 multiplex every request over one connection.
PROTOCOLS = {
    "h1": ["--http1.1", "--parallel-max", "6"],
    "h2": ["--http2", "--parallel-max", "100"],
    "h3": ["--http3-only", "--parallel-max", "100"],
    # extension: HTTP/1.1 limited to one connection (the problem HTTP/2 solves)
    "h1-1conn": ["--http1.1", "--parallel-max", "1"],
}

PRESETS = {
    "pilot": dict(rtts=[0, 200], losses=[0, 5], datasets=["T", "A", "B", "C"], reps=1),
    "core": dict(rtts=[0, 25, 50, 100, 200], losses=[0, 0.5, 1, 2, 5], datasets=["A", "B", "C"], reps=5),
    "small": dict(rtts=[0, 50, 200], losses=[0, 1, 3], datasets=["A", "B", "C"], reps=3),
}

# One line per finished transfer. Fields are space separated; the URL never contains spaces.
# "%{stderr}" sends these lines to stderr, which curl does not buffer. On stdout (a pipe)
# they came out ~12 at a time, so files got the time of the flush, not their own end time.
W_FMT = ("%{stderr}%{url_effective} %{http_version} %{response_code} %{size_download} %{size_header} "
         "%{time_connect} %{time_appconnect} %{time_starttransfer} %{time_total} "
         "%{num_connects} %{exitcode}\n")

RUN_FIELDS = [
    "run_id", "started_at", "rtt_ms", "loss_pct", "jitter_ms", "rate", "protocol", "dataset", "rep",
    "ok", "files_ok", "files_expected", "curl_exit", "http_versions",
    "payload_bytes", "header_bytes",
    "total_s", "wall_s", "t50_s", "t90_s",
    "connect_s", "tls_s", "first_byte_s", "connections",
    "server_cpu_ms", "server_user_ms", "server_sys_ms",
    "client_cpu_ms", "client_user_ms", "client_sys_ms",
    "host_softirq_ms",
    "c_tx_bytes", "c_rx_bytes", "c_tx_pkts", "c_rx_pkts", "c_netem_drops",
    "s_tx_bytes", "s_rx_bytes", "s_tx_pkts", "s_rx_pkts", "s_netem_drops",
    "c_tcp_out_segs", "c_tcp_retrans", "c_udp_out", "c_udp_buf_errors",
    "s_tcp_out_segs", "s_tcp_retrans", "s_udp_out", "s_udp_buf_errors",
    "pcap",
]
FILE_FIELDS = ["run_id", "url", "size", "done_s", "start_s", "time_total", "time_starttransfer"]


# --------------------------------------------------------------------------- docker helpers

def sh(*cmd, check=True):
    r = subprocess.run(list(cmd), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"command failed ({r.returncode}): {' '.join(cmd)}\n{r.stderr.strip()}")
    return r.stdout


def dexec(container, *cmd, check=True):
    return sh("docker", "exec", container, *cmd, check=check)


class CpuCounter:
    """CPU time used by one container, read from its cgroup v2 cpu.stat file on the host.
    Returns total, user space (e.g. nginx's own code, including QUIC) and system (kernel, e.g. TCP)."""

    def __init__(self, name):
        self.name = name
        cid = sh("docker", "inspect", "-f", "{{.Id}}", name).strip()
        # cgroup v2 with Docker's systemd driver (the Ubuntu default)
        self.path = Path(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope/cpu.stat")
        if not self.path.exists():
            sys.exit(f"CPU counter not found for {name}: {self.path}\n"
                     "This script expects cgroup v2 with Docker's systemd cgroup driver.")
        self.method = "host-cgroup"

    def read_cpu_times(self):
        """One read of cpu.stat. Returns {"total", "user", "system"}, all in microseconds.
        All three come from the same read, so they describe the same moment."""
        v = dict(line.split() for line in self.path.read_text().splitlines() if line.strip())
        return {"total": int(v["usage_usec"]), "user": int(v["user_usec"]), "system": int(v["system_usec"])}


def host_softirq_ms():
    """Host-wide CPU time spent in softirq (kernel packet processing that is often not
    charged to any container). Coarse: /proc/stat counts in 10 ms ticks, all CPUs together."""
    fields = Path("/proc/stat").read_text().splitlines()[0].split()
    return int(fields[7]) * 1000 // os.sysconf("SC_CLK_TCK")


def net_counters(sidecar):
    """Interface counters and netem drop count of one side's network namespace."""
    out = dexec(sidecar, "sh", "-c",
                "cd /sys/class/net/eth0/statistics && cat tx_bytes rx_bytes tx_packets rx_packets"
                " && grep -E '^(Tcp|Udp):' /proc/net/snmp && tc -s qdisc show dev eth0")
    lines = out.splitlines()
    tx_b, rx_b, tx_p, rx_p = (int(x) for x in lines[:4])
    m = re.search(r"dropped (\d+)", out)
    # /proc/net/snmp is per network namespace: the kernel's own TCP and UDP counters for this side.
    snmp = {}
    for i in range(4, len(lines) - 1):
        if lines[i].split(":")[0] in ("Tcp", "Udp") and lines[i + 1].split(":")[0] == lines[i].split(":")[0]:
            proto = lines[i].split(":")[0]
            snmp.update({f"{proto}_{k}": int(v) for k, v in zip(lines[i].split()[1:], lines[i + 1].split()[1:])})
    return {"tx_bytes": tx_b, "rx_bytes": rx_b, "tx_pkts": tx_p, "rx_pkts": rx_p,
            "netem_drops": int(m.group(1)) if m else 0,
            "tcp_out_segs": snmp.get("Tcp_OutSegs", 0),
            "tcp_retrans": snmp.get("Tcp_RetransSegs", 0),       # TCP segments resent (HTTP/1.1, HTTP/2)
            "udp_out": snmp.get("Udp_OutDatagrams", 0),          # UDP datagrams sent (HTTP/3)
            "udp_buf_errors": snmp.get("Udp_RcvbufErrors", 0) + snmp.get("Udp_SndbufErrors", 0)}


# --------------------------------------------------------------------------- network

def rate_bps(rate):
    """'20mbit' -> 20000000 (tc's units: kbit, mbit, gbit)."""
    m = re.fullmatch(r"([\d.]+)\s*(k|m|g)?bit", rate.lower())
    if not m:
        sys.exit(f"Cannot read rate {rate!r}, use e.g. 20mbit")
    return float(m.group(1)) * {None: 1, "k": 1e3, "m": 1e6, "g": 1e9}[m.group(2)]


def queue_limit(rate, half_ms):
    """netem's queue holds the packets waiting out the delay plus the normal send queue.
    Size it like a real link: the packets in flight during the one-way delay plus about
    100 ms of buffer at the link rate. Too big a queue would let TCP fill it at 0 % loss
    and inflate the delay by seconds (bufferbloat); too small would add extra losses."""
    if not rate:
        return 1000
    return max(64, math.ceil(rate_bps(rate) * (half_ms / 1000 + 0.1) / (8 * 1514)))


def set_network(rtt_ms, loss_pct, rate, jitter_ms):
    """Apply delay/loss/rate on the egress of both sides. Each side gets half the RTT."""
    half = rtt_ms / 2
    for side in (CLIENT_NET, SERVER_NET):
        cmd = ["tc", "qdisc", "replace", "dev", "eth0", "root", "netem",
               "limit", str(queue_limit(rate, half)), "delay", f"{half}ms"]
        if jitter_ms:
            cmd += [f"{jitter_ms / 2}ms", "distribution", "normal"]
        if loss_pct:
            cmd += ["loss", f"{loss_pct}%"]
        if rate:
            cmd += ["rate", rate]
        dexec(side, *cmd)


def disable_offloads():
    """Without this, the veth sends 64 KB "super packets" and netem drops or delays
    a whole 64 KB block at once instead of single packets, which distorts the loss rate."""
    for side in (CLIENT_NET, SERVER_NET):
        dexec(side, "ethtool", "-K", "eth0", "tso", "off", "gso", "off", "gro", "off", check=False)
        # Even with GSO off, Linux TCP still hands the qdisc 2-segment chunks, so netem dropped
        # 2 segments at a time (TCP retransmissions / netem drops was ~2 in the first sweep).
        # Limiting the device to 1 segment per packet makes TCP losses independent, like QUIC's.
        dexec(side, "ip", "link", "set", "dev", "eth0", "gso_max_segs", "1", check=False)
        details = dexec(side, "ip", "-d", "link", "show", "eth0", check=False)
        if "gso_max_segs 1 " not in details + " ":
            print(f"WARNING: could not set gso_max_segs 1 on {side}; TCP losses may come in pairs", flush=True)


def cpu_governor():
    """CPU frequency settings of the host. 'powersave' lets the clock drop during idle-ish runs,
    which makes the same work show up as more CPU time; the sweep should use 'performance'."""
    base = Path("/sys/devices/system/cpu/cpu0/cpufreq")
    info = {}
    for name in ("scaling_governor", "energy_performance_preference", "scaling_driver"):
        try:
            info[name] = (base / name).read_text().strip()
        except OSError:
            info[name] = "unknown"
    return info


# --------------------------------------------------------------------------- one run

class Runner:
    def __init__(self, args):
        self.args = args
        self.out = ROOT / "results" / args.out
        self.out.mkdir(parents=True, exist_ok=True)
        self.datasets = json.loads((ROOT / "work" / "datasets.json").read_text())
        if not all("globs" in d for d in self.datasets.values()):
            sys.exit("work/datasets.json is from an older version. Run: python3 scripts/gen_datasets.py .")
        self.server_ip = sh("docker", "inspect", "-f",
                            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", SERVER).strip()
        self.cpu = {"server": CpuCounter(SERVER), "client": CpuCounter(CLIENT)}
        self.pool = ThreadPoolExecutor(4)
        self.runs_csv = self.out / "results.csv"
        self.files_csv = self.out / "files.csv"
        self.done = self._load_done()

    def _load_done(self):
        if not self.runs_csv.exists():
            return set()
        with open(self.runs_csv) as f:
            return {(float(r["rtt_ms"]), float(r["loss_pct"]), float(r["jitter_ms"]), r["rate"],
                     r["protocol"], r["dataset"], int(r["rep"])) for r in csv.DictReader(f)}

    def snapshot(self):
        futs = {
            "server_cpu": self.pool.submit(self.cpu["server"].read_cpu_times),
            "client_cpu": self.pool.submit(self.cpu["client"].read_cpu_times),
            "c_net": self.pool.submit(net_counters, CLIENT_NET),
            "s_net": self.pool.submit(net_counters, SERVER_NET),
            "softirq": self.pool.submit(host_softirq_ms),
        }
        return {k: f.result() for k, f in futs.items()}

    def curl(self, protocol, dataset):
        # One glob per file group, e.g. https://server/A/small_[000-499].bin; curl expands it
        # into the individual URLs. "-o /dev/null" applies to every URL of that glob.
        urls = []
        for glob in self.datasets[dataset]["globs"]:
            urls += [glob, "-o", "/dev/null"]
        cmd = ["docker", "exec", CLIENT, "curl", "-sk", "--parallel", *PROTOCOLS[protocol],
               "--resolve", f"server:443:{self.server_ip}",
               "--max-time", str(self.args.timeout),
               "-w", W_FMT, *urls]
        t0 = time.perf_counter()
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, bufsize=1)
        stamped = []
        for line in proc.stderr:            # -s keeps curl's own messages off stderr
            stamped.append((time.perf_counter() - t0, line.split()))
        proc.wait()
        return proc.returncode, time.perf_counter() - t0, stamped

    def run_once(self, rtt, loss, protocol, dataset, rep, record=True, capture=False):
        a = self.args
        run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{protocol}-{dataset}-r{rtt:g}-l{loss:g}-{rep}"
        pcap = ""
        if capture:
            pcap = f"{a.out}_{run_id}.pcap"
            subprocess.Popen(["docker", "exec", CLIENT_NET, "tcpdump", "-i", "eth0", "-s", "0", "-U",
                              "-w", f"/captures/{pcap}", "port", "443"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.0)
        before = self.snapshot()
        exit_code, wall, stamped = self.curl(protocol, dataset)
        after = self.snapshot()
        if capture:
            dexec(CLIENT_NET, "pkill", "-INT", "tcpdump", check=False)
            time.sleep(0.5)
        if not record:
            return None

        transfers = []
        for stamp, f in stamped:
            if len(f) != 11:
                continue
            transfers.append(dict(stamp=stamp, url=f[0], ver=f[1], code=f[2], size=int(f[3]), hdr=int(f[4]),
                                  t_conn=float(f[5]), t_tls=float(f[6]), t_first=float(f[7]),
                                  t_total=float(f[8]), nconn=int(f[9]), exit=int(f[10])))
        expected = self.datasets[dataset]["files"]
        ok_files = [t for t in transfers if t["code"] == "200" and t["exit"] == 0]

        row = {k: "" for k in RUN_FIELDS}
        row.update(run_id=run_id, started_at=datetime.now().isoformat(timespec="seconds"),
                   rtt_ms=rtt, loss_pct=loss, jitter_ms=a.jitter, rate=a.rate, protocol=protocol,
                   dataset=dataset, rep=rep, files_expected=expected, files_ok=len(ok_files),
                   curl_exit=exit_code, wall_s=round(wall, 4), pcap=pcap)
        row["ok"] = int(exit_code == 0 and len(ok_files) == expected)
        if transfers:
            # curl's own clock: a transfer started at (arrival stamp - its time_total).
            # The earliest start is when curl began transferring; this removes `docker exec` start-up time.
            start = min(t["stamp"] - t["t_total"] for t in transfers)
            # Handshake timers: take them from the earliest transfer that opened a new connection.
            # With HTTP/2 multiplexing the earliest-started file can reuse a connection and report 0.
            opened = [t for t in transfers if t["nconn"] > 0] or transfers
            first = min(opened, key=lambda t: t["stamp"] - t["t_total"])
            done = sorted(t["stamp"] - start for t in ok_files) or [math.nan]
            row.update(
                http_versions="/".join(sorted({t["ver"] for t in transfers})),
                payload_bytes=sum(t["size"] for t in transfers),
                header_bytes=sum(t["hdr"] for t in transfers),
                total_s=round(max(t["stamp"] for t in transfers) - start, 4),
                t50_s=round(done[int(0.5 * (len(done) - 1))], 4),
                t90_s=round(done[int(0.9 * (len(done) - 1))], 4),
                connect_s=first["t_conn"], tls_s=first["t_tls"], first_byte_s=first["t_first"],
                connections=sum(t["nconn"] for t in transfers),
            )
            with open(self.files_csv, "a", newline="") as fh:
                w = csv.writer(fh)
                if fh.tell() == 0:
                    w.writerow(FILE_FIELDS)
                for t in transfers:
                    w.writerow([run_id, t["url"], t["size"], round(t["stamp"] - start, 4),
                                round(t["stamp"] - start - t["t_total"], 4), t["t_total"], t["t_first"]])
        for who in ("server", "client"):
            b, e = before[f"{who}_cpu"], after[f"{who}_cpu"]
            row[f"{who}_cpu_ms"] = round((e["total"] - b["total"]) / 1000, 3)
            row[f"{who}_user_ms"] = round((e["user"] - b["user"]) / 1000, 3)
            row[f"{who}_sys_ms"] = round((e["system"] - b["system"]) / 1000, 3)
        row["host_softirq_ms"] = after["softirq"] - before["softirq"]
        for side, key in (("c", "c_net"), ("s", "s_net")):
            for k in ("tx_bytes", "rx_bytes", "tx_pkts", "rx_pkts", "netem_drops",
                      "tcp_out_segs", "tcp_retrans", "udp_out", "udp_buf_errors"):
                row[f"{side}_{k}"] = after[key][k] - before[key][k]

        with open(self.runs_csv, "a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=RUN_FIELDS)
            if fh.tell() == 0:
                w.writeheader()
            w.writerow(row)
        return row

    def write_meta(self):
        meta = {
            "args": vars(self.args),
            "started": datetime.now().isoformat(timespec="seconds"),
            "host": {"kernel": platform.release(), "machine": platform.machine(),
                     "cpus": os.cpu_count(), "cpu_model": _cpu_model()},
            "nginx": dexec(SERVER, "sh", "-c", "nginx -v 2>&1").strip(),
            "openssl_server": dexec(SERVER, "openssl", "version", check=False).strip(),
            "curl": dexec(CLIENT, "curl", "-V").splitlines()[0],
            "cpu_counter": {k: v.method for k, v in self.cpu.items()},
            "cpu_governor": cpu_governor(),
            "server_ip": self.server_ip,
            "datasets": self.datasets,
        }
        (self.out / "meta.json").write_text(json.dumps(meta, indent=2))


def _cpu_model():
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor()


def log_error(out_dir, msg):
    """Print an error and append it to results/<name>/errors.log with a timestamp."""
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} ERROR {msg}".replace("\n", " | ")
    print(line, flush=True)
    with open(out_dir / "errors.log", "a") as fh:
        fh.write(line + "\n")


def est_seconds(rtt, loss):
    """Rough single-connection TCP estimate for 5 MB, used only to order the work cheap-first."""
    if loss == 0:
        return 2 + 4 * rtt / 1000
    bw = min(2.5e6, 1.22 * 1448 / max(rtt / 1000, 0.001) / math.sqrt(loss / 100))
    return 5e6 / bw + 4 * rtt / 1000


# --------------------------------------------------------------------------- main loop

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--preset", choices=PRESETS, help="pilot, core or small")
    p.add_argument("--out", help="results subfolder (default: the preset name)")
    p.add_argument("--rtts", type=float, nargs="+", help="round-trip delays in ms")
    p.add_argument("--losses", type=float, nargs="+", help="loss in %% per direction")
    p.add_argument("--datasets", nargs="+", help="A B C T")
    p.add_argument("--protocols", nargs="+", default=["h1", "h2", "h3"], choices=PROTOCOLS)
    p.add_argument("--reps", type=int)
    p.add_argument("--rate", default="20mbit", help="bandwidth cap on each direction (netem rate)")
    p.add_argument("--jitter", type=float, default=0, help="delay jitter in ms (round trip)")
    p.add_argument("--capture", choices=["none", "first", "all"], default="none",
                   help="tcpdump: none, the first repetition of each combination, or every run")
    p.add_argument("--timeout", type=int, default=600, help="curl --max-time per run, seconds")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--no-netem", action="store_true", help="debug only: do not touch tc (no delay/loss)")
    a = p.parse_args()

    preset = PRESETS.get(a.preset, {})
    a.rtts = a.rtts or preset.get("rtts")
    a.losses = a.losses or preset.get("losses")
    a.datasets = a.datasets or preset.get("datasets")
    a.reps = a.reps or preset.get("reps", 1)
    a.out = a.out or a.preset
    if not (a.rtts and a.losses and a.datasets and a.out):
        p.error("give --preset, or all of --rtts --losses --datasets --out")

    random.seed(a.seed)
    r = Runner(a)
    r.write_meta()
    gov = cpu_governor()
    print(f"CPU governor: {gov['scaling_governor']} ({gov['energy_performance_preference']})", flush=True)
    if gov["scaling_governor"] != "performance":
        print("WARNING: CPU governor is not 'performance', so CPU times depend on how long a run idles.\n"
              "         Fix: echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor",
              flush=True)
    disable_offloads()

    settings = sorted(((rtt, loss) for rtt in a.rtts for loss in a.losses), key=lambda s: est_seconds(*s))
    todo = [(rtt, loss, rep, ds, proto)
            for rtt, loss in settings
            for rep in range(1, a.reps + 1)
            for ds in a.datasets
            for proto in random.sample(a.protocols, len(a.protocols))]
    todo = [t for t in todo if (t[0], t[1], a.jitter, a.rate, t[4], t[3], t[2]) not in r.done]
    total_est = sum(est_seconds(t[0], t[1]) * (0.3 if t[3] == "T" else 1) + 3 for t in todo)
    print(f"{len(todo)} runs to do ({len(r.done)} already done), rough estimate {total_est / 3600:.1f} h"
          f" -> results/{a.out}/", flush=True)
    print(f"CPU counters: {', '.join(f'{k}={v.method}' for k, v in r.cpu.items())}", flush=True)

    t_start, current, n = time.time(), None, 0
    try:
        for rtt, loss, rep, ds, proto in todo:
            # A single failing docker command must not end the whole night. Errors go to
            # errors.log; a failed network setup is tried again before the next run, a failed
            # run is retried once. Skipped runs stay missing from results.csv, so starting
            # the same command again later fills them in.
            if current != (rtt, loss):
                try:
                    if not a.no_netem:
                        set_network(rtt, loss, a.rate, a.jitter)
                    for wp in a.protocols:   # warm-up: one tiny download per protocol, not recorded
                        r.run_once(rtt, loss, wp, "T", 0, record=False)
                    current = (rtt, loss)
                except Exception as e:
                    log_error(r.out, f"network setup rtt={rtt} loss={loss}: {e}")
                    time.sleep(5)
                    continue
            capture = a.capture == "all" or (a.capture == "first" and rep == 1)
            row = None
            for attempt in (1, 2):
                try:
                    row = r.run_once(rtt, loss, proto, ds, rep, capture=capture)
                    break
                except Exception as e:
                    log_error(r.out, f"run rtt={rtt} loss={loss} {ds} {proto} rep {rep}, attempt {attempt}: {e}")
                    time.sleep(5)
            if row is None:
                continue
            n += 1
            elapsed = time.time() - t_start
            print(f"[{n}/{len(todo)} {elapsed / 60:5.1f} min] rtt={rtt:g}ms loss={loss:g}% {ds} {proto:8s} rep {rep}: "
                  f"{'OK ' if row['ok'] else 'FAIL'} total={row['total_s']}s files={row['files_ok']}/{row['files_expected']} "
                  f"http={row['http_versions']} srvCPU={row['server_cpu_ms']}ms", flush=True)
    except KeyboardInterrupt:
        print("\nInterrupted. Run the same command again to continue where it stopped.")
    finally:
        if not a.no_netem:
            for side in (CLIENT_NET, SERVER_NET):
                dexec(side, "tc", "qdisc", "del", "dev", "eth0", "root", check=False)
        print(f"Done {n} runs in {(time.time() - t_start) / 60:.1f} min. Network reset.")


if __name__ == "__main__":
    main()
