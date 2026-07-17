#!/bin/bash
# Launch a single-job ephemeral Buildkite agent for the agent-token/metrics
# poller (bin/poll_metrics.py). Runs inside a Slurm allocation; picks up one
# job on the given queue and exits so the allocation is released.
#
#   $1  queue name (e.g. gpu_4)
#
# Unlike bin/schedule_job.sh, this does not --acquire-job a specific UUID: the
# metrics poller only knows per-queue counts, so each agent grabs any one job.
set -euo pipefail

QUEUE="$1"
AGENT="${BUILDKITE_PATH}/bin/buildkite-agent"
CFG="${BUILDKITE_PATH}/buildkite-agent.cfg"
IDLE_TIMEOUT="${AGENT_IDLE_TIMEOUT:-180}"

# GPU isolation: expose only the render nodes Slurm allocated to this job.
render_devices=""
for d in /dev/dri/renderD*; do
    [ -e "$d" ] && render_devices="${render_devices} --device ${d}"
done

exec "${AGENT}" start \
    --config "${CFG}" \
    --name "${QUEUE}-${SLURM_JOB_ID:-local}-%n" \
    --tags "queue=${QUEUE},render-devices=${render_devices}" \
    --disconnect-after-job \
    --disconnect-after-idle-timeout "${IDLE_TIMEOUT}" \
    --build-path "/tmp/bk-builds-${SLURM_JOB_ID:-$$}"
