#!/usr/bin/env python3
"""Agent-token-only poller for Buildkite -> Slurm.

Unlike poll.py (which reads the REST builds API with a user token and submits one
agent per job UUID), this reads the Buildkite Agent Metrics API with a *cluster
agent token* and submits generic ephemeral agents to match the number of
scheduled jobs per queue. This is the same model agent-stack-k8s and
buildkite-agent-scaler use, and works in deployments where only an agent token
(not a user API token) is available.

Each submitted Slurm job runs bin/schedule_agent.sh, which starts a
`buildkite-agent` that picks up a single job on the queue and exits.

Config via environment:
  BUILDKITE_AGENT_TOKEN   cluster agent token (bkct_...). Required.
  BUILDKITE_PATH          repo root (contains bin/, buildkite-agent.cfg). Required.
  BUILDKITE_QUEUES        comma-separated queues to serve, e.g. "gpu_1,gpu_4". Required.
  MAX_AGENTS_PER_QUEUE    cap on concurrent agents per queue (default 10).
  SLURM_PARTITION         partition to submit to (default "default").
  SLURM_GPU_TYPE          typed GRES name, e.g. "mi355x". If set, GPU count is
                          taken from the trailing _<N> of the queue name and
                          requested as --gres=gpu:<type>:<N>. If unset, no GRES.
  SLURM_TIMELIMIT         agent job time limit (default "01:05:00").
  SLURM_QOS               QOS to submit agents under (e.g. a burst/low-priority
                          QOS to scale into idle capacity). Empty = scheduler default.
"""

import json
import os
import re
import subprocess
import sys
import urllib.request

METRICS_URL = "https://agent.buildkite.com/v3/metrics"


def get_metrics(token):
    req = urllib.request.Request(
        METRICS_URL, headers={"Authorization": f"Token {token}"}
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def gpus_for(queue):
    """GPU count from a queue named <hardware>_<N> (e.g. amd_mi355_4 -> 4)."""
    m = re.search(r"_(\d+)$", queue)
    return int(m.group(1)) if m else 0


def inflight_agents(queue):
    """Count our submitted-but-unfinished agents for this queue (pending+running).

    Counts Slurm state, not just registered agents from /v3/metrics: agents
    still waiting for a GPU slot are PENDING and haven't registered yet, so
    counting only registered ones would over-provision on the next poll.
    """
    result = subprocess.run(
        ["squeue", "-h", "--name", f"bk-{queue}", "-o", "%i"],
        capture_output=True,
        text=True,
    )
    return len([line for line in result.stdout.splitlines() if line.strip()])


def build_sbatch(queue, path, partition, gpu_type, timelimit, qos):
    cmd = [
        "sbatch",
        "--parsable",
        f"--job-name=bk-{queue}",
        f"--partition={partition}",
        f"--time={timelimit}",
        f"--output={os.path.join(path, 'logs')}/agent-{queue}-%j.log",
    ]
    if qos:
        cmd.append(f"--qos={qos}")
    gpus = gpus_for(queue)
    if gpu_type and gpus:
        cmd.append(f"--gres=gpu:{gpu_type}:{gpus}")
    # BUILDKITE_PATH is passed as a positional arg (not env) because Slurm/Spur
    # copies the batch script to a spool dir and does not reliably propagate env.
    cmd += [os.path.join(path, "bin/schedule_agent.sh"), queue, path]
    return cmd


def main():
    token = os.environ["BUILDKITE_AGENT_TOKEN"]
    path = os.environ["BUILDKITE_PATH"]
    queues = [q for q in os.environ.get("BUILDKITE_QUEUES", "").split(",") if q]
    if not queues:
        sys.exit("BUILDKITE_QUEUES is empty; nothing to serve")
    cap = int(os.environ.get("MAX_AGENTS_PER_QUEUE", "10"))
    partition = os.environ.get("SLURM_PARTITION", "default")
    gpu_type = os.environ.get("SLURM_GPU_TYPE", "")
    timelimit = os.environ.get("SLURM_TIMELIMIT", "01:05:00")
    qos = os.environ.get("SLURM_QOS", "")

    metrics = get_metrics(token)
    job_queues = (metrics.get("jobs") or {}).get("queues") or {}
    agent_queues = (metrics.get("agents") or {}).get("queues") or {}

    for queue in queues:
        scheduled = (job_queues.get(queue) or {}).get("scheduled", 0)
        # `have` = agents already registered (from /v3/metrics, incl. any
        # external runners) OR our sbatch'd agents still pending a GPU slot,
        # whichever is larger, so repeated polls converge instead of
        # over-provisioning.
        registered = (agent_queues.get(queue) or {}).get("total", 0)
        have = max(registered, inflight_agents(queue))
        want = min(scheduled, cap)
        launch = max(0, want - have)
        print(
            f"[{queue}] scheduled={scheduled} have={have} cap={cap} launching={launch}",
            flush=True,
        )
        for _ in range(launch):
            cmd = build_sbatch(queue, path, partition, gpu_type, timelimit, qos)
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode == 0:
                print(f"  sbatch ok: job {result.stdout.strip()}", flush=True)
            else:
                print(f"  sbatch failed: {result.stderr.strip()}", flush=True)


if __name__ == "__main__":
    main()
