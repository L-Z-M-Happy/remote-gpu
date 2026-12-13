#!/usr/bin/env python3
"""Scheduler adapters: tmux, Slurm sbatch, and Kubernetes Jobs.

Every launch is a short SSH command. Long work is owned by the remote
scheduler, not by a local daemon.
"""

from __future__ import annotations

import json
import posixpath
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import rgpu_core as core

SCHEDULERS = ("auto", "tmux", "sbatch", "k8s")


def tmux_target(session: str) -> str:
    """Exact tmux target; prevents prefix matches such as exp -> exp2."""
    return "=" + str(session)


def detect(config: dict, cache_path: Path) -> tuple[str, str]:
    requested = str(config.get("scheduler") or "auto").lower()
    if requested in ("tmux", "sbatch", "k8s"):
        return requested, f"explicit {requested}"
    if requested != "auto":
        raise core.ConfigError(
            f"unknown scheduler: {requested!r} (use auto, tmux, sbatch or k8s)"
        )
    if core.remote_has(config, "sbatch", cache_path):
        return "sbatch", "auto: sbatch found"
    if core.remote_has(config, "tmux", cache_path):
        return "tmux", "auto: tmux found"
    raise core.ConfigError(
        "no supported scheduler found on the host: install tmux or Slurm "
        "(sbatch), or use --scheduler k8s with --image/--pvc"
    )


def build_wrapper(
    config: dict,
    run_id: str,
    command: str | None,
    script: str | None,
    gpu: str | None,
    max_hours: float = 0,
    env_setup: str | None = None,
) -> tuple[str, str, str]:
    remote_dir = config["remote_dir"]
    control = posixpath.join(remote_dir, ".rgpu", "jobs")
    wrapper = posixpath.join(control, f"{run_id}.sh")
    log = posixpath.join(remote_dir, "logs", f"{run_id}.log")
    setup = config.get("env_setup", "") if env_setup is None else env_setup
    lines = [
        "#!/usr/bin/env bash",
        "set -u",
        f"cd {core.quote(core.source_dir(config))}",
        "export PYTHONUNBUFFERED=1",
    ]
    if gpu:
        lines.append(f"export CUDA_VISIBLE_DEVICES={core.quote(str(gpu))}")
    if str(setup or "").strip():
        lines.append(str(setup).strip())
    lines += [
        f"mkdir -p {core.quote(posixpath.dirname(log))}",
        'echo "START $(date -Is) HOST $(hostname) RUN ' + run_id + '"',
        'if [ -n "${CUDA_VISIBLE_DEVICES:-}" ]; then '
        'echo "GPU $CUDA_VISIBLE_DEVICES"; fi',
    ]
    if script:
        target = f"bash {core.quote(script)}"
    else:
        target = f"bash -c {core.quote(command or 'true')}"
    if max_hours and max_hours > 0:
        seconds = max(1, int(max_hours * 3600))
        lines += [
            "if command -v timeout >/dev/null 2>&1; then",
            f"  timeout --signal=INT --kill-after=60s {seconds}s {target}",
            "  rc=$?",
            '  if [ "$rc" -eq 124 ]; then echo "__RGP_TIMEOUT__ 124"; fi',
            "else",
            '  echo "warning: timeout not found; --max-hours ignored"',
            f"  {target}",
            "  rc=$?",
            "fi",
        ]
    else:
        lines += [target, "rc=$?"]
    lines += [
        'echo "__RGP_EXIT__ $rc"',
        "exit $rc",
        "",
    ]
    return wrapper, log, "\n".join(lines)


def _write_remote(config: dict, path: str, text: str) -> None:
    parent = posixpath.dirname(path)
    cmd = (
        f"umask 077 && mkdir -p {core.quote(parent)} && "
        f"cat > {core.quote(path)} <<'RGPU_EOF'\n{text}\nRGPU_EOF\n"
        f"chmod 600 {core.quote(path)}"
    )
    proc = core.ssh_run(config, cmd, timeout=30)
    if proc.returncode != 0:
        raise core.RgpuError(
            f"failed to write {path}: " + (proc.stderr or proc.stdout).strip()
        )


def _read_marker(config: dict, log: str, lines: int = 200) -> dict:
    proc = core.ssh_run(
        config, f"tail -n {int(lines)} {core.quote(log)} 2>/dev/null", timeout=30
    )
    text = proc.stdout
    rc = None
    timed_out = False
    for line in text.splitlines():
        if line.startswith("__RGP_EXIT__ "):
            try:
                rc = int(line.rsplit(" ", 1)[1])
            except ValueError:
                rc = None
        elif line.startswith("__RGP_TIMEOUT__"):
            timed_out = True
    return {"rc": rc, "timed_out": timed_out, "tail": text}


def _launch_tmux(
    config: dict, run_id: str, wrapper: str, log: str
) -> dict:
    session = core.slugify(f"{config['project_name']}-{run_id}")[:60]
    source = core.source_dir(config)
    inner = f"bash {core.quote(wrapper)} > {core.quote(log)} 2>&1"
    cmd = (
        f"tmux new-session -d -s {core.quote(session)} "
        f"-c {core.quote(source)} {core.quote(inner)}"
    )
    proc = core.ssh_run(config, cmd, timeout=30)
    if proc.returncode != 0:
        raise core.RgpuError(
            "tmux launch failed: " + (proc.stderr or proc.stdout).strip()
        )
    time.sleep(3)
    alive = core.ssh_run(
        config,
        f"tmux has-session -t {core.quote(tmux_target(session))} 2>/dev/null "
        "&& echo alive || echo dead",
        timeout=20,
    )
    if "alive" not in alive.stdout:
        marker = _read_marker(config, log)
        return {
            "scheduler": "tmux",
            "session": session,
            "job_id": session,
            "status": "finished" if marker["rc"] == 0 else "failed",
            "rc": marker["rc"],
            "log": log,
            "tail": marker["tail"],
        }
    return {
        "scheduler": "tmux",
        "session": session,
        "job_id": session,
        "status": "running",
        "rc": None,
        "log": log,
    }


def _launch_sbatch(
    config: dict,
    run_id: str,
    wrapper: str,
    log: str,
    gpu: str | None,
    max_hours: float,
    options: dict,
) -> dict:
    source = core.source_dir(config)
    control = posixpath.join(config["remote_dir"], ".rgpu", "jobs")
    sbatch_script = posixpath.join(control, f"{run_id}.sbatch")
    directives = [
        f"#SBATCH --job-name={run_id}",
        f"#SBATCH --output={log}",
        f"#SBATCH --error={log}",
        f"#SBATCH --chdir={source}",
    ]
    if options.get("partition"):
        directives.append(f"#SBATCH --partition={options['partition']}")
    if options.get("time"):
        directives.append(f"#SBATCH --time={options['time']}")
    elif max_hours and max_hours > 0:
        directives.append(f"#SBATCH --time={max(1, int(max_hours * 60))}")
    if gpu:
        count = len([part for part in str(gpu).split(",") if part.strip()])
        directives.append(f"#SBATCH --gres=gpu:{max(1, count)}")
    for extra in options.get("sbatch_args") or []:
        value = str(extra).strip()
        if value:
            directives.append(
                value if value.startswith("#SBATCH") else f"#SBATCH {value}"
            )
    text = (
        "#!/usr/bin/env bash\n"
        + "\n".join(directives)
        + "\n\n"
        + f"bash {core.quote(wrapper)}\n"
    )
    _write_remote(config, sbatch_script, text)
    cmd = (
        f"sbatch --parsable {core.quote(sbatch_script)}"
    )
    proc = core.ssh_run(config, cmd, timeout=60)
    if proc.returncode != 0:
        raise core.RgpuError(
            "sbatch failed: " + (proc.stderr or proc.stdout).strip()
        )
    job_id = (proc.stdout.strip().split(";")[0] or "").strip()
    if not job_id:
        raise core.RgpuError("sbatch did not return a job id")
    return {
        "scheduler": "sbatch",
        "job_id": job_id,
        "sbatch_script": sbatch_script,
        "status": "running",
        "rc": None,
        "log": log,
    }


def _launch_k8s(
    config: dict,
    run_id: str,
    wrapper: str,
    log: str,
    gpu: str | None,
    options: dict,
) -> dict:
    image = options.get("image") or ""
    pvc = options.get("pvc") or ""
    mount = options.get("mount_path") or config["remote_dir"]
    namespace = options.get("namespace") or "default"
    if not image or not pvc:
        raise core.RgpuError(
            "k8s scheduler needs --image <container-image> and --pvc <claim-name>"
        )
    name = core.slugify(f"rgpu-{config['project_name']}-{run_id}")[:63]
    container_wrapper = posixpath.join(mount, ".rgpu", "jobs", f"{run_id}.sh")
    container_log = posixpath.join(mount, "logs", f"{run_id}.log")
    container = {
        "name": "job",
        "image": image,
        "command": ["bash", "-lc"],
        "args": [
            f"bash {core.quote(container_wrapper)} 2>&1 | "
            f"tee -a {core.quote(container_log)}"
        ],
        "volumeMounts": [{"name": "workspace", "mountPath": mount}],
    }
    if gpu:
        count = len([part for part in str(gpu).split(",") if part.strip()])
        container["resources"] = {
            "limits": {"nvidia.com/gpu": str(max(1, count))}
        }
    pod_spec = {
        "restartPolicy": "Never",
        "containers": [container],
        "volumes": [
            {
                "name": "workspace",
                "persistentVolumeClaim": {"claimName": pvc},
            }
        ],
    }
    if options.get("service_account"):
        pod_spec["serviceAccountName"] = options["service_account"]
    manifest = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {"app": "rgpu", "project": core.slugify(config["project_name"])},
        },
        "spec": {"backoffLimit": 0, "template": {"spec": pod_spec}},
    }
    kubectl = ["kubectl"]
    if options.get("k8s_context"):
        kubectl += ["--context", options["k8s_context"]]
    kubectl += ["apply", "-f", "-"]
    if not shutil.which("kubectl"):
        raise core.RgpuError(
            "kubectl was not found locally; install it and configure a "
            "kubeconfig before using --scheduler k8s"
        )
    proc = subprocess.run(
        kubectl,
        input=json.dumps(manifest),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if proc.returncode != 0:
        raise core.RgpuError(
            "kubectl apply failed: " + (proc.stderr or proc.stdout).strip()
        )
    return {
        "scheduler": "k8s",
        "job_id": name,
        "namespace": namespace,
        "k8s_context": options.get("k8s_context") or "",
        "status": "running",
        "rc": None,
        "log": log,
    }


def launch(
    config: dict,
    project: Path,
    run_id: str,
    command: str | None,
    script: str | None,
    gpu: str | None,
    scheduler: str,
    max_hours: float,
    options: dict,
    env_setup: str | None = None,
) -> dict:
    wrapper, log, text = build_wrapper(
        config, run_id, command, script, gpu, max_hours, env_setup
    )
    _write_remote(config, wrapper, text)
    if scheduler == "tmux":
        return _launch_tmux(config, run_id, wrapper, log)
    if scheduler == "sbatch":
        return _launch_sbatch(
            config, run_id, wrapper, log, gpu, max_hours, options
        )
    if scheduler == "k8s":
        return _launch_k8s(config, run_id, wrapper, log, gpu, options)
    raise core.RgpuError(f"unknown scheduler: {scheduler}")


def _kubectl(
    job: dict, *args: str, timeout: int = 60
) -> subprocess.CompletedProcess:
    if not shutil.which("kubectl"):
        raise core.RgpuError(
            "kubectl was not found locally; install it and configure a "
            "kubeconfig before using --scheduler k8s"
        )
    cmd = ["kubectl"]
    context = job.get("k8s_context") or ""
    if context:
        cmd += ["--context", context]
    cmd += list(args)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def status(config: dict, job: dict) -> dict:
    scheduler = job.get("scheduler") or "tmux"
    log = job.get("log") or ""
    if job.get("status") == "stopped" or (
        job.get("stopped_at") and job.get("status") != "running"
    ):
        return {"state": "stopped", "rc": job.get("rc")}
    if scheduler == "tmux":
        session = job.get("session") or job.get("job_id")
        if session:
            proc = core.ssh_run(
                config,
                f"tmux has-session -t {core.quote(tmux_target(str(session)))} "
                "2>/dev/null && echo alive || echo dead",
                timeout=20,
            )
            if "alive" in proc.stdout:
                return {"state": "running", "rc": None}
        marker = _read_marker(config, log) if log else {"rc": None, "tail": ""}
        if marker["rc"] == 0:
            return {"state": "finished", "rc": 0, "tail": marker["tail"]}
        if marker["rc"] is not None:
            return {
                "state": "failed",
                "rc": marker["rc"],
                "tail": marker["tail"],
            }
        return {"state": "unknown", "rc": None, "tail": marker.get("tail", "")}

    if scheduler == "sbatch":
        job_id = str(job.get("job_id") or "")
        if job_id:
            proc = core.ssh_run(
                config,
                "sacct -n -P -o JobID,State,ExitCode -j "
                f"{core.quote(job_id)} 2>/dev/null | head -n 1",
                timeout=30,
            )
            line = proc.stdout.strip().splitlines()
            if line and "|" in line[0]:
                _jid, state, exit_code = (line[0].split("|") + ["", ""])[:3]
                state = state.strip().split()[0] if state.strip() else ""
                rc = None
                if exit_code.strip():
                    try:
                        rc = int(exit_code.split(":")[0])
                    except ValueError:
                        rc = None
                if state.startswith("COMPLETED"):
                    return {"state": "finished", "rc": rc or 0}
                if state.startswith(
                    ("RUNNING", "PENDING", "CONFIGURING", "COMPLETING")
                ):
                    return {"state": "running", "rc": None}
                if state.startswith(
                    (
                        "FAILED",
                        "CANCELLED",
                        "TIMEOUT",
                        "OUT_OF_MEMORY",
                        "NODE_FAIL",
                    )
                ):
                    return {"state": "failed", "rc": rc}
            proc = core.ssh_run(
                config,
                f"squeue -h -j {core.quote(job_id)} -o %T 2>/dev/null",
                timeout=30,
            )
            if proc.stdout.strip():
                return {"state": "running", "rc": None}
        marker = _read_marker(config, log) if log else {"rc": None, "tail": ""}
        if marker["rc"] == 0:
            return {"state": "finished", "rc": 0, "tail": marker["tail"]}
        if marker["rc"] is not None:
            return {"state": "failed", "rc": marker["rc"], "tail": marker["tail"]}
        return {"state": "unknown", "rc": None, "tail": marker.get("tail", "")}

    if scheduler == "k8s":
        name = str(job.get("job_id") or "")
        namespace = job.get("namespace") or "default"
        if name:
            proc = _kubectl(
                job, "get", "job", name, "-n", namespace, "-o", "json"
            )
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    data = json.loads(proc.stdout)
                    status_data = data.get("status") or {}
                    if status_data.get("succeeded"):
                        return {"state": "finished", "rc": 0}
                    if status_data.get("failed"):
                        return {"state": "failed", "rc": 1}
                    return {"state": "running", "rc": None}
                except json.JSONDecodeError:
                    pass
        return {"state": "unknown", "rc": None}
    return {"state": "unknown", "rc": None}


def stop(config: dict, job: dict, grace: int = 10) -> dict:
    scheduler = job.get("scheduler") or "tmux"
    if scheduler == "tmux":
        session = job.get("session") or job.get("job_id")
        if not session:
            raise core.RgpuError("job has no tmux session")
        target = core.quote(tmux_target(str(session)))
        core.ssh_run(
            config,
            f"tmux send-keys -t {target} C-c 2>/dev/null || true",
            timeout=20,
        )
        log = job.get("log") or ""
        deadline = time.time() + max(1, grace)
        while time.time() < deadline:
            marker = _read_marker(config, log) if log else {"rc": None}
            if marker.get("rc") is not None:
                return {"state": "stopped", "rc": marker["rc"]}
            time.sleep(1)
        core.ssh_run(
            config,
            f"tmux kill-session -t {target} 2>/dev/null || true",
            timeout=20,
        )
        return {"state": "stopped", "rc": None}

    if scheduler == "sbatch":
        job_id = str(job.get("job_id") or "")
        if not job_id:
            raise core.RgpuError("job has no Slurm job id")
        proc = core.ssh_run(
            config, f"scancel {core.quote(job_id)}", timeout=30
        )
        if proc.returncode != 0:
            raise core.RgpuError(
                "scancel failed: " + (proc.stderr or proc.stdout).strip()
            )
        return {"state": "stopped", "rc": None}

    if scheduler == "k8s":
        name = str(job.get("job_id") or "")
        namespace = job.get("namespace") or "default"
        if not name:
            raise core.RgpuError("job has no Kubernetes job name")
        proc = _kubectl(
            job,
            "delete",
            "job",
            name,
            "-n",
            namespace,
            "--wait=false",
        )
        if proc.returncode != 0:
            raise core.RgpuError(
                "kubectl delete failed: " + (proc.stderr or proc.stdout).strip()
            )
        return {"state": "stopped", "rc": None}

    raise core.RgpuError(f"cannot stop scheduler {scheduler!r}")


def logs(
    config: dict,
    job: dict,
    tail: int,
    follow: bool,
    timeout: float,
) -> str:
    scheduler = job.get("scheduler") or "tmux"
    if scheduler == "k8s":
        name = str(job.get("job_id") or "")
        namespace = job.get("namespace") or "default"
        if not name:
            raise core.RgpuError("job has no Kubernetes job name")
        args = ["logs", f"job/{name}", "-n", namespace, f"--tail={int(tail)}"]
        if follow:
            args.append("-f")
        proc = _kubectl(job, *args, timeout=int(timeout) + 30)
        if proc.returncode != 0:
            raise core.RgpuError(
                "kubectl logs failed: " + (proc.stderr or proc.stdout).strip()
            )
        return proc.stdout

    log = job.get("log") or ""
    if not log:
        raise core.RgpuError("job has no log path")
    if follow:
        cmd = (
            f"timeout {int(timeout)} tail -n +1 -f {core.quote(log)} "
            "2>/dev/null || true"
        )
    else:
        cmd = f"tail -n {int(tail)} {core.quote(log)} 2>/dev/null || true"
    proc = core.ssh_run(config, cmd, timeout=int(timeout) + 30)
    return proc.stdout


def attach_command(config: dict, job: dict) -> str:
    scheduler = job.get("scheduler") or "tmux"
    if scheduler == "tmux":
        session = job.get("session") or job.get("job_id")
        remote = f"tmux attach -t {shlex.quote(tmux_target(str(session)))}"
        return shlex.join(core.ssh_base(config, tty=True) + [remote])
    if scheduler == "sbatch":
        log = job.get("log") or ""
        remote = f"tail -f {shlex.quote(log)}"
        return shlex.join(core.ssh_base(config, tty=True) + [remote])
    if scheduler == "k8s":
        name = job.get("job_id") or ""
        namespace = job.get("namespace") or "default"
        parts = ["kubectl"]
        context = job.get("k8s_context") or ""
        if context:
            parts += ["--context", context]
        parts += ["logs", "-f", f"job/{name}", "-n", namespace]
        return " ".join(shlex.quote(part) for part in parts)
    return ""
