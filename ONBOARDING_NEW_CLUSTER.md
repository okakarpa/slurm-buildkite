# Onboarding a new Spur/Slurm cluster for Buildkite GPU CI

A phased checklist for standing up Buildkite CI on a new Spur (or Slurm-compatible)
cluster using the agent-token metrics poller. Work top-to-bottom; each phase gates
the next. Every `[ ]` is a concrete check with the command and the trap to watch for.

---

---

## Source — which branch to use

These pieces are **not yet in `CliMA/slurm-buildkite` master** — they're proposed upstream but pending merge. **Check whether they've merged first**; if so, use master and skip the fork. Until then:

| You have… | Use | Source (fork branch, until merged) |
|---|---|---|
| Only a cluster **agent token** (`bkct_`) — the typical upstream case | **Agent-token metrics poller** (`bin/poll_metrics.py` + `bin/schedule_agent.sh`) | `okakarpa/slurm-buildkite` @ `feat/agent-token-metrics-poller` — proposed as `CliMA/slurm-buildkite#124` |
| A **user API token** (`bkua_`) | Stock `poll.py` + `SlurmJobScheduler`, **plus** configurable org/partition | `okakarpa/slurm-buildkite` @ `feat/configurable-org-and-partition` — `CliMA/slurm-buildkite#123` (or master + the two env edits) |

Neither path requires editing the CI pipeline/vLLM repo — all cluster-specific values are environment variables.

## Phase 0 — Access & shell

- [ ] **SSH to a login node.** The round-robin alias (`<cluster>-login`) may land on a node
      that rejects your key. If denied, probe specific nodes:
      `for n in <node-ids>; do ssh <user>@<cluster>-$n "bash -lc 'echo OK'"; done`  (e.g. `001 002 003 …`)
      (working node rotates — don't assume the alias works).
- [ ] **Identify the login shell.** If it's `tcsh`/`csh` (common on these), do NOT pass raw
      quoted bash over ssh — wrap scripts: `ssh host "echo <b64> | base64 -d | bash -l"`.
- [ ] **Confirm a shared home (NFS)** visible on compute nodes (`df -h ~`). The agent binary,
      token, and poller must live somewhere every compute node can read. No NFS ⇒ stage per-job.
- [ ] **Confirm compute nodes reach the internet** (agent.buildkite.com, github.com). Test with a
      GPU job that curls them (see Phase 6) — needed for agents to register + checkout.

## Phase 1 — Scheduler CLI compatibility

- [ ] **Version + binary path:** `which -a sbatch squeue; spur --version`. Watch for **version
      skew** (a `~/.local/bin` copy shadowing `/usr/local/bin`) and **partial upgrades** (only
      `spur` replaced, `sbatch`/`squeue` left stale). Fix by pointing `~/.local/bin/*` at the current
      multi-call binary: `for b in sbatch squeue scancel scontrol sacct spur; do ln -sf /usr/local/bin/spur ~/.local/bin/$b; done`
- [ ] **The 5 features stock `CliMA/slurm-buildkite` (SlurmJobScheduler) needs** — submit one job
      with `--job-name`, `--comment "url"`, positional arg, then verify:
  - [ ] `sbatch --parsable` returns a **bare numeric id**
  - [ ] `squeue -o "%k"` and `scontrol show job` return the **`--comment`** value
  - [ ] `squeue --name <name>` filters
  - [ ] positional args reach the script (`$1`)
  - [ ] `%A` resolves in `-o`
  - If any fail ⇒ the cluster's Spur predates `ROCm/spur#443` (v0.5.0). **Either upgrade, or use the
    agent-token poller (below), which doesn't need any of these.**
- [ ] **Note broken tools:** `sinfo` (protobuf decode error) and `sacct`/`sacctmgr` (limited — see
      Phase 3) are often non-functional. Don't build on them.

## Phase 2 — GPU / GRES

- [ ] **Find the GPU type + whether GRES is typed:** `scontrol show node <n> | tr ' ' '\n' | grep Gres`.
      If it shows `gpu:<type>:1` (e.g. `gpu:<model>:1`), requests **must be typed**:
      `--gres=gpu:<type>:N`. Untyped `--gres=gpu:1` / `--gpus=1` may be silently held.
- [ ] **A GPU job launches:** `sbatch --parsable --partition=<p> --gres=gpu:<type>:1 --wrap "hostname"`
      → reaches state `R` (not stuck `PD`/held).
- [ ] **GPU isolation works:** an N-GPU job sees exactly N `/dev/dri/renderD*` (submit with
      `--gres=gpu:<type>:N` and `ls /dev/dri/renderD*` inside).
- [ ] **Partition name:** `scontrol show partition` (Default? named? `<p>` vs `default`).

## Phase 3 — Scheduling policy, QOS & limits

- [ ] **Your account/QOS:** submit a job, `scontrol show job <id> | grep -E 'Account|QOS'`.
- [ ] **Launch reliability:** burst ~6 short GPU jobs; count ran vs held. Any held with
      **`Reason=JobHoldMaxRequeue`** while nodes are idle = **cluster launch instability** (jobs fail
      to launch → requeue → held). Spur surfaces no error; it's a cluster-side bug — escalate, don't chase.
- [ ] **Concurrency / node cap:** burst beyond a few; if excess held with **`QOSGrpNodeLimit`**, your
      QOS has a **group node cap** (shared across all users of the QOS, NOT per-user; value **not**
      exposed by the CLI). This bounds parallelism regardless of idle GPUs.
- [ ] **Look for a burst/overflow QOS:** `spur accounts show qos` → a low-`Prio` QOS (e.g. `*-burst-qos`)
      often **bypasses the node cap** (feasts on idle capacity). Test: `sbatch --qos=<burst> ...`.
      Trade-off: lowest priority (waits when busy) and long jobs are harder to backfill.
- [ ] **Pack vs spread:** burst N single-GPU jobs, check distinct nodes of the running ones
      (`squeue -t R -o %N | sort | uniq -c`). Spread (1/node) + a node cap wastes GPUs; packing is
      a scheduler config (admin-side).

## Phase 4 — Buildkite credentials & queues

- [ ] **Cluster AGENT token (`bkct_`).** Upstream typically issues ONLY this, never a user API token.
      Get it from the k8s ARC secret (`kubectl -n <arc-ns> get secret <agent-token> ...`) or the team.
- [ ] **Confirm the token's org + it can read metrics:**
      `curl -s -H "Authorization: Token <bkct_>" https://agent.buildkite.com/v3/metrics` → shows
      `organization.slug` and per-queue `jobs`/`agents` counts. (A user API token `bkua_` is NOT needed.)
- [ ] **Queue names:** confirm what the CI pipeline emits vs what runners advertise. The generator may
      emit `<hw>_N` while runners advertise `<prefix>_<hw>_N` (e.g. `mi355_N` vs `amd_mi355_N`).
      Align them (remap in the pipeline bootstrap, or have the poller serve the generator's names).
- [ ] **Stage on NFS:** the `buildkite-agent` binary and a `buildkite-agent.cfg` containing
      `token="<bkct_>"`.

## Phase 5 — Deploy the poller

**Agent-token path (recommended; needs only the `bkct_` token):**
- [ ] Clone the poller (see **Source** above — `feat/agent-token-metrics-poller` until upstreamed) on the
      login node; `ln -sf <agent-binary> bin/buildkite-agent`;
      write `buildkite-agent.cfg`; `mkdir logs`.
- [ ] Set env: `BUILDKITE_AGENT_TOKEN`, `BUILDKITE_PATH`, `BUILDKITE_QUEUES=<q1,q2,...>`,
      `SLURM_PARTITION`, `SLURM_GPU_TYPE=<type>`, `MAX_AGENTS_PER_QUEUE`, `SLURM_QOS=<burst>` (to beat
      the node cap), `SLURM_TIMELIMIT`.

**Stock CliMA REST path (only if you have a `bkua_` user API token):**
- [ ] Set `BUILDKITE_ORGANIZATION`, `BUILDKITE_QUEUE`, `.buildkite_token`; add the queue→partition
      mapping or set `SLURM_DEFAULT_PARTITION` (CliMA/slurm-buildkite#123). Uses `poll.py` + `SlurmJobScheduler`.

## Phase 6 — End-to-end validation

- [ ] **Poller launches agents:** run once → `sbatch ok: job N` lines; jobs appear in `squeue`.
- [ ] **Agents get GPUs** (reach `R`, not stuck `PD`/`JobHoldMaxRequeue`). If held → back to Phase 3.
- [ ] **Agents REGISTER — read `spur-<jobid>.out`, NOT the `--output` file.** `buildkite-agent` logs to
      **stderr** (Spur writes it to `spur-<jid>.out`); an empty `--output` (stdout) file is a red herring.
      Look for `Successfully registered agent` + `Ping stream connection established`.
- [ ] **A real job is pulled:** `/v3/metrics` shows `scheduled` ↓ and `running`/`agents` ↑; agent log
      shows `Starting job <uuid> for build ...`.
- [ ] **Queue shows *connected*** in the Buildkite UI.
- [ ] **Scale test:** raise the cap; watch how wide it runs (bounded by GPUs / QOS cap / burst backfill).
- [ ] **Persist it:** cron the poller (~30–60s), or a `while true; do poll_metrics.py; sleep 30; done`.

---

## Gotchas cheat-sheet (traps we actually hit)

| Symptom | Cause | Fix |
|---|---|---|
| Agent job runs but never connects; empty log | `buildkite-agent` logs to **stderr** | read `spur-<jid>.out`, not `--output` |
| `BUILDKITE_PATH: unbound variable`, job fails instantly | Spur copies the script to a spool dir + **does not propagate env** (nor `--export=ALL,VAR=val`) | pass config as **positional args**, not env |
| `sbatch --parsable` / `squeue --name` rejected | Spur < v0.5.0 (pre-`ROCm/spur#443`) | upgrade, or use the agent-token poller |
| GPU job held `JobHoldMaxRequeue`, nodes idle | cluster launch instability (all QOS) | escalate to cluster team — not your bug |
| Excess GPU jobs held `QOSGrpNodeLimit` | shared group node cap on your QOS | use a burst QOS, or get the cap raised |
| `sbatch` accepted but stuck `PD` on typed cluster | untyped `--gres=gpu:1` | use `--gres=gpu:<type>:N` |
| `sbatch`/`squeue` behave like old version after "upgrade" | partial rollout, stale compat binaries | re-point `~/.local/bin` symlinks to current `spur` |
| SSH `Permission denied` on the login alias | round-robin hit a bad node | probe specific `-00N` nodes |
| tcsh errors on remote commands | login shell is tcsh | `ssh host "echo <b64> | base64 -d | bash -l"` |
| Long burst-QOS jobs sit `PD` | low priority needs a long backfill window | shorter time limits, or a higher-priority QOS |
