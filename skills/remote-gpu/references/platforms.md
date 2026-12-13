# Rented GPU platforms: facts worth checking

This is a short, dated fact sheet, not a provider integration. Verify every row
against the provider console before spending money. Last checked: 2026-12.

## Stop vs destroy

| Provider | "Stop" keeps disk? | "Destroy"/terminate deletes disk? | Billing while stopped |
|---|---|---|---|
| AutoDL | Usually yes for the instance's data disk | Yes, treat as irreversible | Usually storage only; check console |
| RunPod | Pod stop may keep volume only if a network volume is attached | Yes for the pod/volume unless detached | Check current policy |
| Vast.ai | Instance stop may keep the disk | Destroy removes the instance | Bandwidth and storage rules vary |
| Lambda | Stop is not always offered; terminate deletes | Yes | Check current policy |
| Paperspace | Stop keeps the machine's disk | Destroy deletes | Storage may still bill |

**Rule:** before `destroy`/`terminate`, copy anything you cannot recreate to a
separate volume or pull it. `rgpu` never powers off or destroys a host.

## Spot / preemptible

- Assume a spot instance can disappear with little notice.
- Save a `latest` checkpoint on a fixed interval, not only at epoch end.
- Keep a resume path that loads the latest checkpoint unconditionally.
- A dead-man timer is a job-level guard, not a provider shutdown. `rgpu
  --max-hours` only stops the job; it never stops the machine.

## Network and SSH

- Some providers give a new host/port after every restart; re-run
  `rgpu host add` or update the registry.
- Proxied SSH may not support `rsync`; use `--transport tar`.
- China networks may need a mirror for pip/conda/HuggingFace; set it inside the
  job or in `env_setup`, not in `rgpu`.

## Disk and inodes

- Check both `df -h` and `df -i`; many small files exhaust inodes first.
- Keep datasets and checkpoints on the large data disk, not the system disk.
- A full disk can kill a job without an exit marker; `rgpu jobs` will report
  `unknown`, not success.

## Images and environments

- On a rented image, the base environment is often the intended one. Do not
  create a new conda env unless the project needs it.
- Record the CUDA/driver/framework triangle in the project, not in `rgpu`.
- Put activation in `env_setup` or in the job script; there is no persistent
  shell.

## Kubernetes

- The PVC must be mounted where the project lives; `--mount-path` is that path
  inside the container.
- The image must contain `bash`, the project's runtime and any `timeout` binary
  used by `--max-hours`.
- `kubectl` runs locally; the kubeconfig must be available to the agent.
